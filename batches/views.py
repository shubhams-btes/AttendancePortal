from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect, get_object_or_404
from django.urls import reverse_lazy
from django.views.generic import (
    ListView,
    CreateView,
    UpdateView,
    DeleteView,
    DetailView,
)

from accounts.models import CustomUser
from students.models import Student
from attendance.models import Attendance
from accounts.views import AdminRequiredMixin
from .forms import CourseForm, BatchForm
from .models import Course, Batch
from django.contrib import messages
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required, user_passes_test

def _is_admin(user):
    return user.is_authenticated and user.role == "ADMIN"
# ==========================================================
# COURSE VIEWS
# ==========================================================

class CourseListView(LoginRequiredMixin, ListView):

    model = Course

    template_name = "batches/course_list.html"

    context_object_name = "courses"

    ordering = ["course_name"]


class CourseCreateView(LoginRequiredMixin, AdminRequiredMixin, CreateView):

    model = Course

    form_class = CourseForm

    template_name = "batches/course_form.html"

    success_url = reverse_lazy("batches:course_list")


class CourseUpdateView(LoginRequiredMixin, AdminRequiredMixin, UpdateView):

    model = Course

    form_class = CourseForm

    template_name = "batches/course_form.html"

    success_url = reverse_lazy("batches:course_list")


class CourseDeleteView(LoginRequiredMixin, AdminRequiredMixin, DeleteView):
    model = Course
    template_name = "batches/course_confirm_delete.html"
    success_url = reverse_lazy("batches:course_list")

    def post(self, request, *args, **kwargs):
        from django.db.models import ProtectedError
        from django.contrib import messages
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            messages.error(request, "Cannot delete this course — it has batches assigned to it.")
            return redirect("batches:course_list")


# ==========================================================
# BATCH VIEWS
# ==========================================================

class BatchListView(LoginRequiredMixin, ListView):

    model = Batch

    template_name = "batches/batch_list.html"

    context_object_name = "batches"

    ordering = ["-start_date"]

    def get_queryset(self):

        if self.request.user.role == CustomUser.Role.ADMIN:
            return Batch.objects.select_related(
                "course",
                "trainer"
            )

        # Trainers see their current batches by default; completed batches
        # live under a separate "Completed" view (?view=completed).
        qs = Batch.objects.select_related(
            "course",
            "trainer"
        ).filter(
            trainer=self.request.user
        )

        if self._show_completed():
            return qs.filter(status=Batch.Status.COMPLETED)

        return qs.exclude(status=Batch.Status.COMPLETED)

    def _show_completed(self):
        return self.request.GET.get("view") == "completed"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["show_completed"] = self._show_completed()
        return context


class BatchDetailView(LoginRequiredMixin, DetailView):
    model = Batch
    template_name = "batches/batch_detail.html"
    context_object_name = "batch"

    def get_queryset(self):
        qs = Batch.objects.select_related("course", "trainer")
        if self.request.user.role == CustomUser.Role.ADMIN:
            return qs
        return qs.filter(trainer=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        batch = self.object
        today = timezone.localdate()

        # Attendance list: only active students, and none at all once the
        # batch is completed (attendance is closed for it).
        if batch.is_completed:
            students = []
        else:
            students = list(
                batch.students.filter(status=Student.Status.ACTIVE)
                .order_by("first_name", "last_name")
            )

        # Map each student → their attendance record for today
        today_map = {
            a.student_id: a
            for a in Attendance.objects.filter(
                student__in=students,
                attendance_date=today
            )
        }
        for s in students:
            s.todays_attendance = today_map.get(s.id)

        context["students"] = students
        context["attendance_closed"] = batch.is_completed
        context["can_complete"], _ = batch.can_mark_completed(self.request.user)
        context["ends_early"] = today < batch.end_date
        context["can_mark_attendance"] = (
            not batch.is_completed
            and (self.request.user.role == CustomUser.Role.ADMIN
                 or batch.trainer_id == self.request.user.id)
        )
        # Students Mark All Present would change: no record yet, or Absent.
        context["unmarked_count"] = sum(
            1 for s in students
            if s.todays_attendance is None
            or s.todays_attendance.status == Attendance.Status.ABSENT
        )
        return context


class BatchCreateView(LoginRequiredMixin, AdminRequiredMixin, CreateView):

    model = Batch

    form_class = BatchForm

    template_name = "batches/batch_form.html"

    success_url = reverse_lazy("batches:batch_list")


class BatchUpdateView(LoginRequiredMixin, AdminRequiredMixin, UpdateView):

    model = Batch

    form_class = BatchForm

    template_name = "batches/batch_form.html"

    success_url = reverse_lazy("batches:batch_list")


class BatchDeleteView(LoginRequiredMixin, AdminRequiredMixin, DeleteView):

    model = Batch

    template_name = "batches/batch_confirm_delete.html"

    success_url = reverse_lazy("batches:batch_list")
    

@user_passes_test(_is_admin)
@require_POST
def refresh_batch_status(request):
    """
    Sync stored batch status to the current date:
    UPCOMING → ACTIVE once start_date has arrived.
    COMPLETED is left untouched (manual only).
    """
    today = timezone.now().date()

    activated = Batch.objects.filter(
        status=Batch.Status.UPCOMING,
        start_date__lte=today,
    ).update(status=Batch.Status.ACTIVE)

    if activated:
        messages.success(request, f"{activated} batch(es) activated.")
    else:
        messages.info(request, "No batches needed activation.")

    return redirect("batches:batch_list")


@login_required
@require_POST
def complete_batch(request, pk):
    """
    Trainer (or admin) marks a batch COMPLETED. This is always a manual
    click -- never automatic from end_date -- since batches are often
    extended or finish early. Completed batches stop accepting attendance
    and drop out of the trainer's current lists and reports.
    """
    if request.user.role == CustomUser.Role.ADMIN:
        batch = get_object_or_404(Batch, pk=pk)
    else:
        batch = get_object_or_404(Batch, pk=pk, trainer=request.user)

    allowed, reason = batch.can_mark_completed(request.user)
    if not allowed:
        messages.error(request, reason)
        return redirect("batches:batch_detail", pk=batch.pk)

    batch.status = Batch.Status.COMPLETED
    batch.is_registration_open = False
    batch.save(update_fields=["status", "is_registration_open", "updated_at"])

    messages.success(request, f"Batch {batch.batch_code} marked as completed.")
    return redirect("batches:batch_list")


@login_required
@require_POST
def mark_all_present(request, pk):
    """
    Manual fallback: mark every active student in the batch PRESENT for
    today in one click. Students already marked Present or on Leave are left
    alone; Absent is upgraded to Present (same rules as the single P button).
    """
    from django.db import IntegrityError, transaction
    from attendance.utils import is_holiday

    if request.user.role == CustomUser.Role.ADMIN:
        batch = get_object_or_404(Batch, pk=pk)
    else:
        batch = get_object_or_404(Batch, pk=pk, trainer=request.user)

    if batch.is_completed:
        messages.error(request, "This batch is completed. Attendance can no longer be marked.")
        return redirect("batches:batch_detail", pk=batch.pk)

    today = timezone.localdate()

    if is_holiday(today, batch):
        messages.error(request, "Today is a weekend, holiday or OO day for this batch.")
        return redirect("batches:batch_detail", pk=batch.pk)

    now = timezone.localtime().time()
    students = batch.students.filter(status=Student.Status.ACTIVE)

    marked = upgraded = skipped_existing = skipped_prereg = 0

    with transaction.atomic():
        existing = {
            a.student_id: a
            for a in Attendance.objects.select_for_update().filter(
                student__in=students, attendance_date=today
            )
        }

        for student in students:
            reg_date = student.registration_date.date() if student.registration_date else None
            if reg_date and today < reg_date:
                skipped_prereg += 1
                continue

            record = existing.get(student.id)

            if record is None:
                try:
                    with transaction.atomic():
                        Attendance.objects.create(
                            student=student,
                            attendance_date=today,
                            attendance_time=now,
                            status=Attendance.Status.PRESENT,
                        )
                    marked += 1
                except IntegrityError:
                    # A face scan landed for this student just now.
                    skipped_existing += 1

            elif record.status == Attendance.Status.ABSENT:
                record.status = Attendance.Status.PRESENT
                record.attendance_time = now
                record.reason = None
                record.save(update_fields=["status", "attendance_time", "reason"])
                upgraded += 1

            else:
                skipped_existing += 1

    total = marked + upgraded
    if total:
        msg = f"{total} student(s) marked present for today."
        if skipped_existing:
            msg += f" {skipped_existing} already marked (Present/Leave) were left unchanged."
        messages.success(request, msg)
    else:
        messages.info(request, "Everyone is already marked for today. Nothing changed.")

    return redirect("batches:batch_detail", pk=batch.pk)
