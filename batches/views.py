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

        # Fetch the batch's students
        students = list(batch.students.all())   # adjust related_name/filter if needed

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
        can_complete, complete_reason = batch.can_mark_completed(self.request.user, today)
        context["can_complete"] = can_complete
        context["complete_reason"] = complete_reason
        context["last_working_day"] = batch.last_working_day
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
    Trainer (or admin) marks a batch COMPLETED, allowed from the batch's
    last working day onwards. Completed batches stop accepting attendance
    and drop out of the trainer's current batch list.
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
