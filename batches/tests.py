from datetime import date, timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from accounts.models import CustomUser
from attendance.models import Attendance
from students.models import Student

from .models import Batch, Course


def _weekday_on_or_before(d):
    """Nearest Mon–Fri on or before d (WEEKEND_DAYS is Sat/Sun)."""
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


class BatchCompletionTests(TestCase):

    def setUp(self):
        self.trainer = CustomUser.objects.create_user(
            username="trainer1", password="x", role="TRAINER", phone="9000000001"
        )
        self.other = CustomUser.objects.create_user(
            username="trainer2", password="x", role="TRAINER", phone="9000000002"
        )
        course = Course.objects.create(course_name="AI")
        self.end = _weekday_on_or_before(date.today())
        self.batch = Batch.objects.create(
            batch_code="B1",
            course=course,
            trainer=self.trainer,
            start_date=self.end - timedelta(days=30),
            end_date=self.end,
            status=Batch.Status.ACTIVE,
        )
        self.student = Student.objects.create(
            first_name="S", last_name="One", email="s1@example.com",
            phone="8000000001", batch=self.batch, status=Student.Status.ACTIVE,
        )
        self.client.force_login(self.trainer)

    # --- last working day / completion permission -----------------------

    def test_last_working_day_skips_weekend(self):
        saturday = self.end + timedelta(days=(5 - self.end.weekday()))
        self.batch.end_date = saturday
        self.assertEqual(self.batch.last_working_day, saturday - timedelta(days=1))

    def test_trainer_can_complete_on_last_working_day(self):
        resp = self.client.post(reverse("batches:batch_complete", args=[self.batch.pk]))
        self.assertRedirects(resp, reverse("batches:batch_list"))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.COMPLETED)
        self.assertFalse(self.batch.is_registration_open)

    def test_trainer_cannot_complete_before_last_working_day(self):
        self.batch.end_date = self.end + timedelta(days=14)
        self.batch.save()
        self.client.post(reverse("batches:batch_complete", args=[self.batch.pk]))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.ACTIVE)

    def test_other_trainer_cannot_complete(self):
        self.client.force_login(self.other)
        resp = self.client.post(reverse("batches:batch_complete", args=[self.batch.pk]))
        self.assertEqual(resp.status_code, 404)

    # --- trainer batch list / dashboard ---------------------------------

    def test_completed_batch_hidden_from_trainer_current_list(self):
        self.batch.status = Batch.Status.COMPLETED
        self.batch.save()
        resp = self.client.get(reverse("batches:batch_list"))
        self.assertNotIn(self.batch, resp.context["batches"])
        resp = self.client.get(reverse("batches:batch_list") + "?view=completed")
        self.assertIn(self.batch, resp.context["batches"])

    def test_completed_batch_hidden_from_trainer_dashboard(self):
        self.batch.status = Batch.Status.COMPLETED
        self.batch.save()
        resp = self.client.get(reverse("dashboard:dashboard"))
        self.assertNotIn(self.batch, list(resp.context["recent_batches"]))
        self.assertEqual(resp.context["total_students"], 0)

    # --- attendance blocked for completed batches -----------------------

    @mock.patch("students.views.is_holiday", return_value=False)
    def test_manual_present_blocked_when_completed(self, _):
        self.batch.status = Batch.Status.COMPLETED
        self.batch.save()
        self.client.post(reverse("students:mark_present", args=[self.student.pk]))
        self.assertFalse(Attendance.objects.filter(student=self.student).exists())

    @mock.patch("students.views.is_holiday", return_value=False)
    def test_manual_present_allowed_when_active(self, _):
        self.client.post(reverse("students:mark_present", args=[self.student.pk]))
        self.assertTrue(Attendance.objects.filter(student=self.student).exists())

    def test_manual_leave_blocked_when_completed(self):
        self.batch.status = Batch.Status.COMPLETED
        self.batch.save()
        self.client.post(
            reverse("students:mark_leave", args=[self.student.pk]),
            {"start_date": self.end, "end_date": self.end, "reason": "x"},
        )
        self.assertFalse(Attendance.objects.filter(student=self.student).exists())

    # --- batch detail page ----------------------------------------------

    def test_detail_shows_complete_button_and_closes_attendance(self):
        resp = self.client.get(reverse("batches:batch_detail", args=[self.batch.pk]))
        self.assertContains(resp, reverse("batches:batch_complete", args=[self.batch.pk]))
        self.assertContains(resp, reverse("students:mark_present", args=[self.student.pk]))

        self.batch.status = Batch.Status.COMPLETED
        self.batch.save()
        resp = self.client.get(reverse("batches:batch_detail", args=[self.batch.pk]))
        self.assertNotContains(resp, reverse("batches:batch_complete", args=[self.batch.pk]))
        self.assertNotContains(resp, reverse("students:mark_present", args=[self.student.pk]))
        self.assertContains(resp, "Attendance marking is disabled")


class AppDisplayNameTests(TestCase):

    def test_login_page_shows_display_name(self):
        resp = self.client.get(reverse("accounts:login"))
        self.assertContains(resp, "BTES Smart Attendance App")
        self.assertNotContains(resp, "AI Lab Attendance System")
