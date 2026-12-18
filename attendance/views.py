import base64
import os
import uuid
from .utils import is_holiday
import csv
import io
from datetime import datetime
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views import View
from django.shortcuts import redirect, get_object_or_404
from .services import confirm_lab_check_out, mark_attendance, mark_lab_attendance
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from accounts.views import AdminRequiredMixin
from django.views.generic import TemplateView, ListView
from django.views.decorators.http import require_POST
from django.utils.decorators import method_decorator
from .models import Attendance, Device
from batches.models import Batch
from .models import Holiday
from .forms import OOForm,HolidayForm, HolidayCSVForm
from .timing import ScanTimer, log_client_timing, proxy_queue_ms


MAX_CAPTURE_BYTES = 8 * 1024 * 1024
ALLOWED_CAPTURE_TYPES = {"image/jpeg": "jpg", "image/png": "png"}


def _read_capture(request):
    """
    Get the kiosk photo from the request. Returns (capture, size_kb, error).

    Kiosk pages send a JPEG file in the "photo" field (small, fast to upload).
    A base64 data URL in "image" is still accepted so tablets still showing
    an older, cached copy of the page keep working.
    """
    photo = request.FILES.get("photo")
    if photo is not None:
        if photo.size > MAX_CAPTURE_BYTES:
            return None, None, "Image too large."
        if photo.content_type not in ALLOWED_CAPTURE_TYPES:
            return None, None, "Unsupported image type."
        return photo, round(photo.size / 1024), None

    image_data = request.POST.get("image")
    if not image_data:
        return None, None, "No image received."
    if len(image_data) > MAX_CAPTURE_BYTES:
        return None, None, "Image too large."
    return image_data, round(len(image_data) / 1024), None


def _save_capture(capture):
    """Write the kiosk photo (uploaded file or data URL) to a temp file."""
    upload_dir = os.path.join(settings.MEDIA_ROOT, "attendance")
    os.makedirs(upload_dir, exist_ok=True)

    if isinstance(capture, str):
        header, encoded = capture.split(",", 1)
        chunks = [base64.b64decode(encoded)]
        ext = "jpg" if "image/jpeg" in header else "png"
    else:
        chunks = capture.chunks()
        ext = ALLOWED_CAPTURE_TYPES[capture.content_type]

    image_path = os.path.join(upload_dir, f"{uuid.uuid4().hex}.{ext}")

    with open(image_path, "wb") as image_file:
        for chunk in chunks:
            image_file.write(chunk)

    return image_path


class AttendanceView(View):

    template_name = "attendance/attendance_home.html"

    def get(self, request):

        return render(
            request,
            self.template_name
        )

    def post(self, request):
        capture, image_kb, error = _read_capture(request)
        if error:
            return JsonResponse({"success": False, "message": error})

        if is_holiday():
            return JsonResponse({
                "success": False,
                "message": "Today is a holiday. Attendance cannot be marked."
            })

        timer = ScanTimer("attendance")
        queued = proxy_queue_ms(request)
        if queued is not None:
            timer.note("proxy_queue_ms", queued)
        outcome = "error"
        image_path = None
        try:
            with timer.step("save_image"):
                image_path = _save_capture(capture)

            result = mark_attendance(image_path, timer=timer)

            if result["success"]:
                outcome = "marked"
                return JsonResponse({
                    "success": True,
                    "student": str(result["student"]),
                    "confidence": float(result["attendance"].confidence_score),  # Decimal → float for JSON
                    "message": result["message"],
                    "timing": timer.as_dict(),
                })

            outcome = result.get("message", "failed")
            return JsonResponse({**result, "timing": timer.as_dict()})

        except Exception as e:
            outcome = f"error: {e}"
            return JsonResponse({"success": False, "message": str(e), "timing": timer.as_dict()})

        finally:
            # Always remove the temp capture — even on exception. Honors
            # "Temporary Image Deletion" and prevents orphaned face images.
            if image_path and os.path.exists(image_path):
                os.remove(image_path)
            timer.log(outcome, image_kb=image_kb)
                

class OOListCreateView(LoginRequiredMixin, View):
    """Trainer's OO page: list their OO periods + create new ones."""
    template_name = "attendance/oo_manage.html"

    def get(self, request):
        oo_periods = Holiday.objects.filter(
            type=Holiday.Type.OO,
            batch__trainer=request.user,
        ).select_related("batch").order_by("-start_date")

        return self._render(request, OOForm(trainer=request.user), oo_periods)

    def post(self, request):
        form = OOForm(request.POST, trainer=request.user)

        oo_periods = Holiday.objects.filter(
            type=Holiday.Type.OO,
            batch__trainer=request.user,
        ).select_related("batch").order_by("-start_date")

        if not form.is_valid():
            return self._render(request, form, oo_periods)

        batch_choice = form.cleaned_data["batch"]
        start = form.cleaned_data["start_date"]
        end = form.cleaned_data["end_date"]
        reason = form.cleaned_data["reason"]

        # Resolve which batches this OO applies to.
        if batch_choice == "all":
            batches = Batch.objects.filter(trainer=request.user).exclude(
                status=Batch.Status.COMPLETED
            )
        else:
            # Verify the selected batch really belongs to this trainer.
            batch = get_object_or_404(Batch, pk=batch_choice, trainer=request.user)
            batches = [batch]

        # One Holiday row per batch (batch-keyed model → "all" = many rows).
        created = 0
        for b in batches:
            Holiday.objects.create(
                type=Holiday.Type.OO,
                start_date=start,
                end_date=end,
                reason=reason,
                batch=b,
                created_by=request.user,
            )
            created += 1

        messages.success(request, f"OO marked for {created} batch(es).")
        return redirect("attendance:oo_manage")

    def _render(self, request, form, oo_periods):
        from django.shortcuts import render
        return render(request, self.template_name, {
            "form": form,
            "oo_periods": oo_periods,
        })


class OODeleteView(LoginRequiredMixin, View):
    """Delete an OO period — only the owning trainer may."""
    def post(self, request, pk):
        oo = get_object_or_404(
            Holiday,
            pk=pk,
            type=Holiday.Type.OO,
            batch__trainer=request.user,   # scope: only their own OO
        )
        oo.delete()
        messages.success(request, "OO period removed.")
        return redirect("attendance:oo_manage")
            
class HolidayAdminListView(LoginRequiredMixin, AdminRequiredMixin, ListView):
    model = Holiday
    template_name = "attendance/holiday_admin_list.html"
    context_object_name = "holidays"
    paginate_by = 20

    def get_queryset(self):
        qs = Holiday.objects.select_related("batch", "created_by").order_by("-start_date")
        # Optional filter: ?type=OO or ?type=HOLIDAY
        htype = self.request.GET.get("type")
        if htype in ("OO", "HOLIDAY"):
            qs = qs.filter(type=htype)
        return qs

class HolidayAdminView(LoginRequiredMixin, AdminRequiredMixin, View):
    template_name = "attendance/holiday_admin.html"

    def get(self, request):
        return self._render(request)

    def _render(self, request, holiday_form=None, csv_form=None):
        from django.shortcuts import render
        holidays = Holiday.objects.filter(
            type=Holiday.Type.HOLIDAY
        ).select_related("created_by").order_by("-start_date")

        return render(request, self.template_name, {
            "holidays": holidays,
            "holiday_form": holiday_form or HolidayForm(),
            "csv_form": csv_form or HolidayCSVForm(),
        })

    def post(self, request):
        action = request.POST.get("action")

        if action == "add_single":
            return self._add_single(request)
        elif action == "upload_csv":
            return self._upload_csv(request)

        messages.error(request, "Unknown action.")
        return redirect("attendance:holiday_admin")

    def _add_single(self, request):
        form = HolidayForm(request.POST)
        if not form.is_valid():
            return self._render(request, holiday_form=form)

        d = form.cleaned_data["date"]
        reason = form.cleaned_data["reason"]

        # Skip if a global holiday already exists on that date
        if Holiday.objects.filter(type=Holiday.Type.HOLIDAY, batch__isnull=True, start_date=d).exists():
            messages.warning(request, f"A holiday already exists on {d}. Skipped.")
            return redirect("attendance:holiday_admin")

        Holiday.objects.create(
            type=Holiday.Type.HOLIDAY,
            start_date=d,
            reason=reason,
            batch=None,
            created_by=request.user,
        )
        messages.success(request, f"Holiday added for {d}.")
        return redirect("attendance:holiday_admin")

    def _upload_csv(self, request):
        form = HolidayCSVForm(request.POST, request.FILES)
        if not form.is_valid():
            return self._render(request, csv_form=form)

        f = request.FILES["file"]

        # Basic guards: extension + size
        if not f.name.lower().endswith(".csv"):
            messages.error(request, "Please upload a .csv file.")
            return redirect("attendance:holiday_admin")
        if f.size > 1 * 1024 * 1024:
            messages.error(request, "File too large (max 1MB).")
            return redirect("attendance:holiday_admin")

        try:
            decoded = f.read().decode("utf-8")
        except UnicodeDecodeError:
            messages.error(request, "Could not read the file. Ensure it is UTF-8 CSV.")
            return redirect("attendance:holiday_admin")

        reader = csv.DictReader(io.StringIO(decoded))

        # Validate headers
        if not reader.fieldnames or "date" not in reader.fieldnames or "reason" not in reader.fieldnames:
            messages.error(request, "CSV must have 'date' and 'reason' columns.")
            return redirect("attendance:holiday_admin")

        # Existing global holiday dates → skip duplicates
        existing = set(
            Holiday.objects.filter(type=Holiday.Type.HOLIDAY, batch__isnull=True)
            .values_list("start_date", flat=True)
        )

        created = 0
        skipped_dupe = 0
        errors = []

        to_create = []
        seen_in_file = set()

        for i, row in enumerate(reader, start=2):  # start=2: row 1 is header
            date_str = (row.get("date") or "").strip()
            reason = (row.get("reason") or "").strip()

            if not date_str or not reason:
                errors.append(f"Row {i}: missing date or reason.")
                continue

            try:
                d = datetime.strptime(date_str, "%Y-%m-%d").date()
            except ValueError:
                errors.append(f"Row {i}: invalid date '{date_str}' (use YYYY-MM-DD).")
                continue

            if d in existing or d in seen_in_file:
                skipped_dupe += 1
                continue

            seen_in_file.add(d)
            to_create.append(Holiday(
                type=Holiday.Type.HOLIDAY,
                start_date=d,
                reason=reason,
                batch=None,
                created_by=request.user,
            ))

        if to_create:
            Holiday.objects.bulk_create(to_create)
            created = len(to_create)

        # Build a clear summary
        parts = [f"Imported {created} holiday(s)."]
        if skipped_dupe:
            parts.append(f"{skipped_dupe} skipped (already exist).")
        if errors:
            parts.append(f"{len(errors)} row(s) had errors.")

        if created:
            messages.success(request, " ".join(parts))
        else:
            messages.warning(request, " ".join(parts))

        # Surface first few errors so the admin can fix the file
        for e in errors[:5]:
            messages.error(request, e)

        return redirect("attendance:holiday_admin")


class HolidayDeleteView(LoginRequiredMixin, AdminRequiredMixin, View):
    def post(self, request, pk):
        # Only global holidays are deletable here — NOT trainer OO.
        holiday = get_object_or_404(Holiday, pk=pk, type=Holiday.Type.HOLIDAY, batch__isnull=True)
        holiday.delete()
        messages.success(request, "Holiday deleted.")
        return redirect("attendance:holiday_admin")
    


class LabAttendanceView(View):
    template_name = "attendance/lab_attendance.html"

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name)

    def post(self, request):
        # Validate the device token (sent from localStorage via JS)
        token = request.POST.get("device_token")
        device = Device.objects.filter(token=token, is_active=True).first() if token else None
        if device is None:
            return JsonResponse({"success": False, "message": "This device is not registered for AI Lab."})

        capture, image_kb, error = _read_capture(request)
        if error:
            return JsonResponse({"success": False, "message": error})

        timer = ScanTimer("lab")
        queued = proxy_queue_ms(request)
        if queued is not None:
            timer.note("proxy_queue_ms", queued)
        outcome = "error"
        image_path = None
        try:
            with timer.step("save_image"):
                image_path = _save_capture(capture)

            result = mark_lab_attendance(image_path, device=device, timer=timer)

            if result["success"]:
                outcome = result["action"]
                # check_in / in_lab (too early to exit) / confirm_check_out
                payload = {
                    "success": True,
                    "action": result["action"],
                    "student": str(result["student"]),
                    "message": result["message"],
                    "timing": timer.as_dict(),
                }
                for key in ("check_in", "exit_after", "minutes_in", "ticket"):
                    if key in result:
                        payload[key] = result[key]
                if "ticket" in result:
                    payload["confirm_seconds"] = settings.LAB_EXIT_CONFIRM_SECONDS
                return JsonResponse(payload)
            outcome = result.get("message", "failed")
            return JsonResponse({**result, "timing": timer.as_dict()})
        except Exception as e:
            outcome = f"error: {e}"
            return JsonResponse({"success": False, "message": str(e), "timing": timer.as_dict()})
        finally:
            if image_path and os.path.exists(image_path):
                os.remove(image_path)
            timer.log(outcome, image_kb=image_kb)


class LabExitView(View):
    """The student tapped "Exit Lab" on the kiosk: redeem the scan's ticket."""

    def post(self, request):
        token = request.POST.get("device_token")
        device = Device.objects.filter(token=token, is_active=True).first() if token else None
        if device is None:
            return JsonResponse({"success": False, "message": "This device is not registered for AI Lab."})
        result = confirm_lab_check_out(request.POST.get("ticket"), device=device)
        if result["success"]:
            return JsonResponse({
                "success": True,
                "action": "check_out",
                "student": str(result["student"]),
                "message": result["message"],
                "duration": result["duration"],
            })
        return JsonResponse(result)


class LabSetupView(View):
    """One-time: opening /lab/setup/<token>/ provisions this iPad (stores token in localStorage)."""
    def get(self, request, token):
        device = get_object_or_404(Device, token=token, is_active=True)
        return render(request, "attendance/lab_setup.html", {"token": token, "device": device})


class ScanTimingView(View):
    """
    The kiosk page posts its own side of a scan's timing here (photo
    encoding, upload round trip, hold-still wait) so tablet scans can be
    diagnosed from the server log. Logs only; stores nothing.
    """

    def post(self, request):
        scan_id = request.POST.get("scan_id", "")
        if not (len(scan_id) == 8 and all(c in "0123456789abcdef" for c in scan_id)):
            return HttpResponse(status=400)
        log_client_timing(scan_id, request.POST)
        return HttpResponse(status=204)
