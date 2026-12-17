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

    # --- completion permission -----------------------------------------

    def test_trainer_can_complete_batch(self):
        resp = self.client.post(reverse("batches:batch_complete", args=[self.batch.pk]))
        self.assertRedirects(resp, reverse("batches:batch_list"))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.COMPLETED)
        self.assertFalse(self.batch.is_registration_open)

    def test_trainer_can_complete_before_end_date(self):
        # Batches can finish early: no date restriction on the manual click.
        self.batch.end_date = self.end + timedelta(days=30)
        self.batch.save()
        self.client.post(reverse("batches:batch_complete", args=[self.batch.pk]))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.COMPLETED)

    def test_batch_not_auto_completed_after_end_date(self):
        self.batch.end_date = self.end - timedelta(days=10)
        self.batch.save()
        self.client.get(reverse("batches:batch_list"))
        self.client.get(reverse("batches:batch_detail", args=[self.batch.pk]))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.ACTIVE)
        self.assertEqual(self.batch.effective_status, Batch.Status.ACTIVE)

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


class AttendanceVisibilityAndBulkTests(TestCase):
    """Completed-batch and inactive students are hidden; Mark All Present."""

    def setUp(self):
        from attendance.models import LabAttendance
        self.trainer = CustomUser.objects.create_user(
            username="t1", password="x", role="TRAINER", phone="9200000001"
        )
        course = Course.objects.create(course_name="AI")
        self.day = _weekday_on_or_before(date.today())

        def batch(code, status):
            return Batch.objects.create(
                batch_code=code, course=course, trainer=self.trainer,
                start_date=self.day - timedelta(days=30),
                end_date=self.day + timedelta(days=30), status=status,
            )
        self.active_batch = batch("ACT", Batch.Status.ACTIVE)
        self.done_batch = batch("DONE", Batch.Status.COMPLETED)

        def student(n, b, status=Student.Status.ACTIVE):
            return Student.objects.create(
                first_name=f"F{n}", last_name="L", email=f"v{n}@example.com",
                phone=f"870000000{n}", batch=b, status=status,
            )
        self.a1 = student(1, self.active_batch)
        self.a2 = student(2, self.active_batch)
        self.inactive = student(3, self.active_batch, Student.Status.INACTIVE)
        self.done = student(4, self.done_batch)
        for s in (self.a1, self.inactive, self.done):
            LabAttendance.objects.create(student=s, attendance_date=self.day, check_in_time="10:00")
        self.client.force_login(self.trainer)

    # --- hidden from lists and reports ----------------------------------

    def test_batch_detail_lists_only_active_students(self):
        resp = self.client.get(reverse("batches:batch_detail", args=[self.active_batch.pk]))
        self.assertEqual(set(resp.context["students"]), {self.a1, self.a2})

    def test_completed_batch_detail_lists_no_students(self):
        resp = self.client.get(reverse("batches:batch_detail", args=[self.done_batch.pk]))
        self.assertEqual(resp.context["students"], [])

    def test_daily_report_hides_completed_and_inactive(self):
        resp = self.client.get(reverse("reports:daily"), {"date": self.day.isoformat()})
        shown = {row["student"] for row in resp.context["report"]}
        self.assertEqual(shown, {self.a1, self.a2})
        self.assertNotIn(self.done_batch, list(resp.context["batches"]))

    def test_monthly_report_hides_completed_and_inactive(self):
        resp = self.client.get(reverse("reports:monthly"),
                               {"year": self.day.year, "month": self.day.month})
        shown = {row["student"] for row in resp.context["report"]}
        self.assertEqual(shown, {self.a1, self.a2})

    def test_batch_report_ignores_completed_batch(self):
        resp = self.client.get(reverse("reports:batch"),
                               {"batch": self.done_batch.pk, "date": self.day.isoformat()})
        self.assertEqual(resp.context["report"], [])

    def test_student_history_hides_completed_and_inactive(self):
        resp = self.client.get(reverse("reports:student"))
        self.assertEqual(set(resp.context["students"]), {self.a1, self.a2})
        resp = self.client.get(reverse("reports:student"), {"student": self.done.pk})
        self.assertEqual(resp.status_code, 404)

    def test_lab_reports_hide_completed_and_inactive(self):
        resp = self.client.get(reverse("reports:lab_daily"), {"date": self.day.isoformat()})
        self.assertEqual({r["student"] for r in resp.context["rows"]}, {self.a1})
        resp = self.client.get(reverse("reports:lab_monthly"),
                               {"year": self.day.year, "month": self.day.month})
        self.assertEqual({r["student"] for r in resp.context["report"]}, {self.a1})

    # --- mark all present ------------------------------------------------

    @mock.patch("attendance.utils.is_holiday", return_value=False)
    def test_mark_all_present(self, _):
        Attendance.objects.create(
            student=self.a2, attendance_date=date.today(), attendance_time="00:00",
            status=Attendance.Status.LEAVE,
        )
        self.client.post(reverse("batches:mark_all_present", args=[self.active_batch.pk]))
        today = Attendance.objects.filter(attendance_date=date.today())
        self.assertEqual(today.get(student=self.a1).status, Attendance.Status.PRESENT)
        self.assertEqual(today.get(student=self.a2).status, Attendance.Status.LEAVE)  # untouched
        self.assertFalse(today.filter(student=self.inactive).exists())

    @mock.patch("attendance.utils.is_holiday", return_value=False)
    def test_mark_all_present_blocked_for_completed_batch(self, _):
        self.client.post(reverse("batches:mark_all_present", args=[self.done_batch.pk]))
        self.assertFalse(Attendance.objects.filter(student=self.done).exists())

    @mock.patch("attendance.utils.is_holiday", return_value=True)
    def test_mark_all_present_blocked_on_holiday(self, _):
        self.client.post(reverse("batches:mark_all_present", args=[self.active_batch.pk]))
        self.assertFalse(Attendance.objects.exists())

    def test_mark_all_present_other_trainer_forbidden(self):
        other = CustomUser.objects.create_user(
            username="t2", password="x", role="TRAINER", phone="9200000002"
        )
        self.client.force_login(other)
        resp = self.client.post(reverse("batches:mark_all_present", args=[self.active_batch.pk]))
        self.assertEqual(resp.status_code, 404)

    @mock.patch("students.views.is_holiday", return_value=False)
    def test_single_present_blocked_for_inactive_student(self, _):
        self.client.post(reverse("students:mark_present", args=[self.inactive.pk]))
        self.assertFalse(Attendance.objects.filter(student=self.inactive).exists())
