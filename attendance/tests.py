from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

import numpy as np
from django.test import TestCase

from batches.models import Batch, Course
from students.models import FaceProfile, Student

from . import face_matcher


def _unit(seed):
    v = np.random.default_rng(seed).standard_normal(512).astype(np.float32)
    return v / np.linalg.norm(v)


class FaceMatcherTests(TestCase):

    def setUp(self):
        face_matcher.invalidate_gallery()
        course = Course.objects.create(course_name="AI")
        batch = Batch.objects.create(
            batch_code="B1", course=course,
            start_date=date.today() - timedelta(days=10),
            end_date=date.today() + timedelta(days=10),
            status=Batch.Status.ACTIVE,
        )
        self.students = []
        for i in range(5):
            s = Student.objects.create(
                first_name=f"S{i}", last_name="X", email=f"s{i}@example.com",
                phone=f"800000000{i}", batch=batch, status=Student.Status.ACTIVE,
            )
            FaceProfile.objects.create(
                student=s, face_encoding=_unit(i).tolist(), is_verified=True
            )
            self.students.append(s)
        self.batch = batch

    def _scan(self, embedding):
        """Run recognize_face with the camera stubbed to return `embedding`."""
        face = SimpleNamespace(embedding=np.asarray(embedding, dtype=np.float32))
        with mock.patch.object(face_matcher.cv2, "imread", return_value=np.zeros((4, 4, 3))), \
             mock.patch.object(face_matcher.app, "get", return_value=[face]):
            return face_matcher.recognize_face("unused.png")

    def test_matches_correct_student(self):
        for i, student in enumerate(self.students):
            noisy = _unit(i) * 3.0 + _unit(100 + i) * 0.3   # scaled + noise
            result = self._scan(noisy)
            self.assertTrue(result["success"])
            self.assertEqual(result["student"], student)
            self.assertGreater(result["confidence"], 65)

    def test_confidence_matches_cosine_similarity(self):
        probe = _unit(2) + _unit(200) * 0.2
        expected = float(np.dot(probe, _unit(2)) / np.linalg.norm(probe)) * 100
        result = self._scan(probe)
        self.assertAlmostEqual(result["confidence"], round(expected, 2), places=2)

    def test_unknown_face_rejected(self):
        result = self._scan(_unit(999))
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "Face not recognized.")

    def test_newly_registered_student_recognised_without_restart(self):
        self._scan(_unit(0))   # builds the gallery
        new = Student.objects.create(
            first_name="New", last_name="Y", email="new@example.com",
            phone="8100000000", batch=self.batch, status=Student.Status.ACTIVE,
        )
        FaceProfile.objects.create(student=new, face_encoding=_unit(50).tolist(), is_verified=True)
        self.assertEqual(self._scan(_unit(50))["student"], new)

    def test_deleted_student_no_longer_matched(self):
        self._scan(_unit(0))
        self.students[0].delete()
        self.assertFalse(self._scan(_unit(0))["success"])

    def test_unverified_profiles_ignored(self):
        FaceProfile.objects.filter(student=self.students[1]).update(is_verified=False)
        face_matcher.invalidate_gallery()
        self.assertFalse(self._scan(_unit(1))["success"])

    def test_no_profiles(self):
        FaceProfile.objects.all().delete()
        self.assertFalse(self._scan(_unit(0))["success"])

    def test_no_face_and_multiple_faces(self):
        with mock.patch.object(face_matcher.cv2, "imread", return_value=np.zeros((4, 4, 3))):
            with mock.patch.object(face_matcher.app, "get", return_value=[]):
                self.assertEqual(face_matcher.recognize_face("x")["message"], "No face detected.")
            with mock.patch.object(face_matcher.app, "get", return_value=[1, 2]):
                self.assertEqual(face_matcher.recognize_face("x")["message"], "Multiple faces detected.")
