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


def _face(embedding, size):
    """Fake insightface face: a size x size box and an embedding."""
    return SimpleNamespace(
        embedding=np.asarray(embedding, dtype=np.float32),
        bbox=np.array([0, 0, size, size], dtype=np.float32),
    )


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
             mock.patch.object(face_matcher, "_detect_faces", return_value=[face]):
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
            with mock.patch.object(face_matcher, "_detect_faces", return_value=[]):
                self.assertEqual(face_matcher.recognize_face("x")["message"], "No face detected.")
            two_similar = [_face(_unit(0), 200), _face(_unit(1), 180)]
            with mock.patch.object(face_matcher, "_detect_faces", return_value=two_similar):
                self.assertEqual(face_matcher.recognize_face("x")["message"], "Multiple faces detected.")

    def _scan_faces(self, faces):
        with mock.patch.object(face_matcher.cv2, "imread", return_value=np.zeros((4, 4, 3))), \
             mock.patch.object(face_matcher, "_detect_faces", return_value=faces):
            return face_matcher.recognize_face("unused.png")

    def test_largest_face_used_when_clearly_bigger(self):
        # Student close to the camera (200px) with someone behind (100px).
        result = self._scan_faces([_face(_unit(999), 100), _face(_unit(3), 200)])
        self.assertTrue(result["success"])
        self.assertEqual(result["student"], self.students[3])

    def test_background_face_alone_does_not_matter(self):
        # Even if the background person is registered, the big face wins.
        result = self._scan_faces([_face(_unit(1), 90), _face(_unit(2), 220)])
        self.assertEqual(result["student"], self.students[2])

    def test_similar_sized_faces_still_rejected(self):
        # 200px vs 160px -> area ratio 1.56 < 2.0
        result = self._scan_faces([_face(_unit(1), 200), _face(_unit(2), 160)])
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "Multiple faces detected.")


class ScanTimingTests(TestCase):

    def setUp(self):
        face_matcher.invalidate_gallery()

    @mock.patch("attendance.views.is_holiday", return_value=False)
    def test_scan_response_and_log_include_timing(self, _):
        from django.urls import reverse
        face = SimpleNamespace(embedding=_unit(1))
        with mock.patch.object(face_matcher, "_detect_faces", return_value=[face]), \
             mock.patch.object(face_matcher.cv2, "imread", return_value=np.zeros((4, 4, 3))), \
             self.assertLogs("attendance.timing", level="INFO") as logs:
            resp = self.client.post(reverse("attendance:attendance"),
                                    {"image": "data:image/png;base64,AAAA"})
        timing = resp.json()["timing"]
        self.assertEqual(len(timing["scan_id"]), 8)
        for step in ("save_image", "read_image", "detect", "embed", "load_gallery", "other"):
            self.assertIn(step, timing)
        self.assertIn(timing["scan_id"], logs.output[0])
        self.assertIn("detect=", logs.output[0])
        self.assertIn("embed=", logs.output[0])

    def test_client_timing_logged(self):
        from django.urls import reverse
        with self.assertLogs("attendance.timing", level="INFO") as logs:
            resp = self.client.post(reverse("attendance:scan_timing"), {
                "scan_id": "abcd1234", "device": "ipad", "encode_ms": "180",
                "round_trip_ms": "2400", "image_kb": "650", "junk": "x",
            })
        self.assertEqual(resp.status_code, 204)
        line = logs.output[0]
        self.assertIn("abcd1234 [client:ipad]", line)
        self.assertIn("round_trip_ms=2400", line)
        self.assertNotIn("junk", line)

    def test_client_timing_rejects_bad_scan_id(self):
        from django.urls import reverse
        resp = self.client.post(reverse("attendance:scan_timing"), {"scan_id": "<script>"})
        self.assertEqual(resp.status_code, 400)


class CaptureUploadTests(TestCase):
    """Kiosk sends a JPEG file; the old base64 data URL still works."""

    def setUp(self):
        face_matcher.invalidate_gallery()

    def _post(self, data):
        from django.urls import reverse
        face = SimpleNamespace(embedding=_unit(1))
        with mock.patch("attendance.views.is_holiday", return_value=False), \
             mock.patch.object(face_matcher, "_detect_faces", return_value=[face]), \
             mock.patch.object(face_matcher.cv2, "imread", return_value=np.zeros((4, 4, 3))):
            return self.client.post(reverse("attendance:attendance"), data)

    def test_jpeg_file_upload_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        photo = SimpleUploadedFile("capture.jpg", b"\xff\xd8\xff" + b"0" * 2048, content_type="image/jpeg")
        resp = self._post({"photo": photo})
        body = resp.json()
        self.assertIn("timing", body)               # reached face matching
        self.assertEqual(body["message"], "Face not recognized.")

    def test_unsupported_file_type_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        photo = SimpleUploadedFile("x.gif", b"GIF89a", content_type="image/gif")
        self.assertEqual(self._post({"photo": photo}).json()["message"], "Unsupported image type.")

    def test_legacy_data_url_still_accepted(self):
        body = self._post({"image": "data:image/png;base64,AAAA"}).json()
        self.assertIn("timing", body)

    def test_no_image(self):
        self.assertEqual(self._post({}).json()["message"], "No image received.")


class BuildAndMatchLoggingTests(TestCase):

    def setUp(self):
        face_matcher.invalidate_gallery()

    def _client_log(self, **extra):
        from django.urls import reverse
        with self.assertLogs("attendance.timing", level="INFO") as logs:
            self.client.post(reverse("attendance:scan_timing"), {
                "scan_id": "abcd1234", "device": "ipad",
                "upload_ms": "900", "response_ms": "450", **extra,
            })
        return logs.output[0]

    def test_current_page_build_not_flagged(self):
        from .timing import BUILD_ID
        line = self._client_log(page_build=BUILD_ID)
        self.assertIn(f"page_build={BUILD_ID}", line)
        self.assertNotIn("STALE", line)
        self.assertIn("upload_ms=900", line)
        self.assertIn("response_ms=450", line)

    def test_old_page_flagged_stale(self):
        self.assertIn("STALE PAGE", self._client_log(page_build="0000000"))
        self.assertIn("page_build=missing", self._client_log())

    @mock.patch("attendance.views.is_holiday", return_value=False)
    def test_failed_match_logs_best_score_and_build(self, _):
        from django.urls import reverse
        from .timing import BUILD_ID
        course = Course.objects.create(course_name="AI")
        batch = Batch.objects.create(
            batch_code="B9", course=course, start_date=date.today(),
            end_date=date.today() + timedelta(days=5), status=Batch.Status.ACTIVE,
        )
        st = Student.objects.create(
            first_name="Z", last_name="Z", email="z@example.com", phone="8999999999",
            batch=batch, status=Student.Status.ACTIVE,
        )
        FaceProfile.objects.create(student=st, face_encoding=_unit(5).tolist(), is_verified=True)
        faces = [_face(_unit(500), 220), _face(_unit(501), 80)]
        with mock.patch.object(face_matcher, "_detect_faces", return_value=faces), \
             mock.patch.object(face_matcher.cv2, "imread", return_value=np.zeros((4, 4, 3))), \
             self.assertLogs("attendance.timing", level="INFO") as logs:
            resp = self.client.post(reverse("attendance:attendance"),
                                    {"image": "data:image/png;base64,AAAA"})
        line = logs.output[0]
        self.assertEqual(resp.json()["message"], "Face not recognized.")
        self.assertNotIn("best_match", resp.json()["timing"])   # never sent to the page
        self.assertIn(f"build={BUILD_ID}", line)
        self.assertIn("faces=2", line)
        self.assertIn("best_match=", line)
        self.assertIn(f"best_student_id={st.pk}", line)


class NetworkTimingTests(TestCase):

    def test_proxy_queue_ms_from_nginx_header(self):
        import time as _t
        from django.test import RequestFactory
        from .timing import proxy_queue_ms
        rf = RequestFactory()
        req = rf.post("/", HTTP_X_REQUEST_START=f"t={_t.time() - 0.25:.3f}")
        self.assertTrue(200 <= proxy_queue_ms(req) <= 2000)
        self.assertIsNone(proxy_queue_ms(rf.post("/")))
        self.assertIsNone(proxy_queue_ms(rf.post("/", HTTP_X_REQUEST_START="t=garbage")))
        self.assertIsNone(proxy_queue_ms(rf.post("/", HTTP_X_REQUEST_START="t=1")))  # absurd clock

    def test_network_phases_logged(self):
        from django.urls import reverse
        with self.assertLogs("attendance.timing", level="INFO") as logs:
            self.client.post(reverse("attendance:scan_timing"), {
                "scan_id": "abcd1234", "device": "ipad", "first_byte_ms": "1100",
                "connect_ms": "0", "tls_ms": "0", "new_connection": "0", "download_ms": "3",
            })
        line = logs.output[0]
        for part in ("first_byte_ms=1100", "connect_ms=0", "new_connection=0", "download_ms=3"):
            self.assertIn(part, line)


class LabExitConfirmationTests(TestCase):
    """AI Lab: no check-out before the minimum time; exit needs a tap."""

    def setUp(self):
        from datetime import datetime, time
        from django.utils import timezone as tz
        from .models import Device, LabAttendance
        self.LabAttendance = LabAttendance
        course = Course.objects.create(course_name="AI")
        batch = Batch.objects.create(
            batch_code="L1", course=course,
            start_date=date.today() - timedelta(days=10),
            end_date=date.today() + timedelta(days=10),
            status=Batch.Status.ACTIVE,
        )
        self.student = Student.objects.create(
            first_name="Lab", last_name="User", email="lab@example.com",
            phone="8111111111", batch=batch, status=Student.Status.ACTIVE,
        )
        self.device = Device.objects.create(name="Lab iPad", token="tok-1")
        self.other_device = Device.objects.create(name="Other", token="tok-2")
        self.now = tz.make_aware(datetime.combine(date.today(), time(12, 0)))
        patches = [
            mock.patch("attendance.services.timezone.localtime", return_value=self.now),
            mock.patch("attendance.services.is_holiday", return_value=False),
            mock.patch("attendance.services.recognize_face", return_value={
                "success": True, "student": self.student, "confidence": 90.0}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _checked_in_at(self, hh, mm):
        from datetime import time
        return self.LabAttendance.objects.create(
            student=self.student, attendance_date=date.today(),
            check_in_time=time(hh, mm), device=self.device)

    def _scan(self):
        from .services import mark_lab_attendance
        return mark_lab_attendance("x.jpg", device=self.device)

    def _confirm(self, ticket, token="tok-1"):
        from django.urls import reverse
        return self.client.post(reverse("attendance:lab_exit"),
                                {"ticket": ticket, "device_token": token}).json()

    def test_first_scan_checks_in(self):
        self.assertEqual(self._scan()["action"], "check_in")
        self.assertTrue(self.LabAttendance.objects.filter(student=self.student).exists())

    def test_scan_before_minimum_time_does_not_check_out(self):
        lab = self._checked_in_at(11, 30)            # 30 min, minimum is 50
        result = self._scan()
        self.assertEqual(result["action"], "in_lab")
        self.assertEqual(result["exit_after"], "12:20")
        self.assertNotIn("ticket", result)
        lab.refresh_from_db()
        self.assertIsNone(lab.check_out_time)

    def test_scan_after_minimum_time_only_offers_exit(self):
        lab = self._checked_in_at(11, 0)
        result = self._scan()
        self.assertEqual(result["action"], "confirm_check_out")
        self.assertEqual(result["minutes_in"], 60)
        lab.refresh_from_db()
        self.assertIsNone(lab.check_out_time)    # nothing saved until the tap

    def test_confirm_checks_out_once(self):
        lab = self._checked_in_at(11, 0)
        ticket = self._scan()["ticket"]
        body = self._confirm(ticket)
        self.assertTrue(body["success"])
        self.assertEqual(body["duration"], 60)
        lab.refresh_from_db()
        self.assertIsNotNone(lab.check_out_time)
        again = self._confirm(ticket)
        self.assertFalse(again["success"])
        self.assertIn("already complete", again["message"])

    def test_ticket_from_another_device_rejected(self):
        lab = self._checked_in_at(11, 0)
        ticket = self._scan()["ticket"]
        self.assertFalse(self._confirm(ticket, token="tok-2")["success"])
        lab.refresh_from_db()
        self.assertIsNone(lab.check_out_time)

    def test_unregistered_device_rejected(self):
        self._checked_in_at(11, 0)
        ticket = self._scan()["ticket"]
        body = self._confirm(ticket, token="nope")
        self.assertIn("not registered", body["message"])

    def test_tampered_ticket_rejected(self):
        lab = self._checked_in_at(11, 0)
        ticket = self._scan()["ticket"]
        self.assertFalse(self._confirm(ticket[:-1] + ("A" if ticket[-1] != "A" else "B"))["success"])
        lab.refresh_from_db()
        self.assertIsNone(lab.check_out_time)

    def test_expired_ticket_rejected(self):
        from django.test import override_settings
        lab = self._checked_in_at(11, 0)
        ticket = self._scan()["ticket"]
        with override_settings(LAB_EXIT_CONFIRM_SECONDS=-1):
            body = self._confirm(ticket)
        self.assertFalse(body["success"])
        self.assertIn("timed out", body["message"])
        lab.refresh_from_db()
        self.assertIsNone(lab.check_out_time)

    def test_lab_page_has_exit_prompt(self):
        from django.urls import reverse
        html = self.client.get(reverse("attendance:lab_attendance")).content.decode()
        self.assertIn('id="exitPrompt"', html)
        self.assertIn(reverse("attendance:lab_exit"), html)
