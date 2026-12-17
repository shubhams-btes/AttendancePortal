from django.db import models
from accounts.models import CustomUser

class Course(models.Model):

    course_name = models.CharField(max_length=100, unique=True)

    description = models.TextField(blank=True)

    duration_weeks = models.PositiveIntegerField(default=24)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["course_name"]

    def __str__(self):
        return self.course_name
    
    
class Batch(models.Model):

    class Status(models.TextChoices):
        UPCOMING = "UPCOMING", "Upcoming"
        ACTIVE = "ACTIVE", "Active"
        COMPLETED = "COMPLETED", "Completed"

    batch_code = models.CharField(
        max_length=50,
        unique=True
    )

    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        related_name="batches"
    )

    trainer = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"role": "TRAINER"},
        related_name="batches"
    )

    start_date = models.DateField()

    end_date = models.DateField()

    is_registration_open = models.BooleanField(default=False)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.UPCOMING
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-start_date"]

    def __str__(self):
        return self.batch_code
    
    @property
    def effective_status(self):
        """
        Status accounting for dates, so behavior is correct even if the
        admin hasn't pressed 'Refresh Status' yet. COMPLETED is always
        manual and wins over any date logic.
        """
        from django.utils import timezone

        if self.status == self.Status.COMPLETED:
            return self.Status.COMPLETED

        today = timezone.now().date()

        if self.status == self.Status.UPCOMING and self.start_date <= today:
            return self.Status.ACTIVE

        return self.status

    @property
    def is_completed(self):
        return self.status == self.Status.COMPLETED

    @property
    def last_working_day(self):
        """
        The batch's last working day: end_date, stepped back over weekends,
        global holidays and this batch's OO days. Falls back to end_date if
        every day back to start_date is non-working.
        """
        from datetime import timedelta
        from attendance.utils import is_holiday

        day = self.end_date
        while day >= self.start_date:
            if not is_holiday(day, self):
                return day
            day -= timedelta(days=1)
        return self.end_date

    def can_mark_completed(self, user, today=None):
        """
        The batch's trainer (or an admin) may mark it COMPLETED from its last
        working day onwards. Returns (allowed, reason_if_not).
        """
        from django.utils import timezone

        if self.is_completed:
            return False, "This batch is already completed."

        if user.role != "ADMIN" and self.trainer_id != user.id:
            return False, "You can only complete your own batches."

        today = today or timezone.localdate()
        last_day = self.last_working_day
        if today < last_day:
            return False, (
                f"This batch can be marked completed on its last working day "
                f"({last_day:%d %b %Y}) or later."
            )

        return True, ""