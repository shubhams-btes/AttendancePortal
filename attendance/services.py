from datetime import date, datetime, timedelta

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone

from .face_matcher import recognize_face
from .models import Attendance
from .utils import is_holiday
from students.models import Student
from django.db import IntegrityError
from batches.models import Batch

def mark_attendance(image_path, timer=None):
    """
    Process attendance from a captured image.

    Returns:
        {
            success,
            message,
            student,
            attendance
        }
    """

    result = recognize_face(image_path, timer=timer)

    if not result["success"]:

        return result

    student = result["student"]

    confidence = result["confidence"]

    if student.status != Student.Status.ACTIVE:

        return {"success": False,"message": "Student is not active."}
    
    today = date.today()

    # Block marking on weekends, holidays, or when this student's batch is OO.
    if is_holiday(today, student.batch):
        return {"success": False, "message": "Attendance is closed today (holiday / trainer OO)."}
        
    # Gate on the BATCH being active too — using effective_status so a batch
    # that started today works immediately, even if the stored field hasn't
    # been refreshed yet.
    if student.batch.effective_status != Batch.Status.ACTIVE:
        return {"success": False, "message": "Attendance is not open for this batch."}

    today = date.today()

    if Attendance.objects.filter(student=student, attendance_date=today).exists():
        return {"success": False, "message": "Attendance already marked today."}

    try:
        attendance = Attendance.objects.create(
            student=student,
            attendance_date=today,
            attendance_time=timezone.localtime().time(),
            confidence_score=confidence,
            status=Attendance.Status.PRESENT,
        )
    except IntegrityError:
        # Two rapid scans raced past the .exists() check; the unique
        # constraint caught the duplicate. Treat as already-marked.
        return {"success": False, "message": "Attendance already marked today."}

    return {
        "success": True,
        "message": "Attendance marked successfully.",
        "student": student,
        "attendance": attendance,
    }
    
def mark_lab_attendance(image_path, device=None, timer=None):
    """Lab scan: first scan = check in, second = check out. One session/day."""
    result = recognize_face(image_path, timer=timer)
    if not result["success"]:
        return result

    student = result["student"]
    confidence = result["confidence"]

    if student.status != Student.Status.ACTIVE:
        return {"success": False, "message": "Student is not active."}

    today = date.today()

    if is_holiday(today, student.batch):
        return {"success": False, "message": "AI Lab is closed today (holiday / OO)."}

    if student.batch.effective_status != Batch.Status.ACTIVE:
        return {"success": False, "message": "Lab attendance is not open for this batch."}

    from .models import LabAttendance   # adjust import to where you put it

    existing = LabAttendance.objects.filter(student=student, attendance_date=today).first()

    if existing is None:
        # First scan → CHECK IN
        try:
            lab = LabAttendance.objects.create(
                student=student,
                attendance_date=today,
                check_in_time=timezone.localtime().time(),
                device=device,
            )
        except IntegrityError:
            return {"success": False, "message": "Lab session already active."}
        return {
            "success": True,
            "action": "check_in",
            "message": f"Checked in to AI Lab.",
            "student": student,
            "confidence": confidence,
        }

    elif existing.check_out_time is None:
        # Second scan: nothing is saved here. Too early → just say so;
        # otherwise offer "Exit Lab" with a short-lived signed ticket that
        # confirm_lab_check_out() redeems when the student taps the button.
        minutes_in = _minutes_since(existing.check_in_time)
        check_in = existing.check_in_time.strftime("%H:%M")
        min_minutes = settings.LAB_MIN_SESSION_MINUTES
        if minutes_in < min_minutes:
            exit_after = (datetime.combine(today, existing.check_in_time)
                          + timedelta(minutes=min_minutes)).strftime("%H:%M")
            return {
                "success": True,
                "action": "in_lab",
                "message": f"Already in AI Lab since {check_in}. You can exit after {exit_after}.",
                "student": student,
                "confidence": confidence,
                "check_in": check_in,
                "exit_after": exit_after,
                "minutes_in": minutes_in,
            }
        return {
            "success": True,
            "action": "confirm_check_out",
            "message": f"In AI Lab since {check_in} ({minutes_in} min).",
            "student": student,
            "confidence": confidence,
            "check_in": check_in,
            "minutes_in": minutes_in,
            "ticket": _exit_signer().sign(_ticket_payload(existing, device)),
        }

    else:
        # Already checked out today → done (one session/day)
        return {"success": False, "message": "Your AI Lab session for today is already complete."}

# ---- AI Lab exit confirmation -------------------------------------------

_EXIT_SALT = "attendance.lab-exit"


def _exit_signer():
    return signing.TimestampSigner(salt=_EXIT_SALT)


def _ticket_payload(lab, device):
    device_id = device.pk if device is not None else 0
    return f"{lab.pk}:{lab.student_id}:{lab.attendance_date.isoformat()}:{device_id}"


def _minutes_since(check_in_time):
    now = timezone.localtime()
    start = datetime.combine(now.date(), check_in_time)
    return max(0, int((now.replace(tzinfo=None) - start).total_seconds() // 60))


def confirm_lab_check_out(ticket, device=None):
    """
    Save the check-out offered by a "confirm_check_out" scan. The ticket is
    signed by the server, tied to that lab record, student, date and kiosk
    device, and expires after LAB_EXIT_CONFIRM_SECONDS, so it can't be
    replayed later or used to check out someone else.
    """
    from .models import LabAttendance

    try:
        payload = _exit_signer().unsign(
            ticket or "", max_age=settings.LAB_EXIT_CONFIRM_SECONDS)
    except signing.SignatureExpired:
        return {"success": False, "message": "Exit timed out. Please scan again."}
    except signing.BadSignature:
        return {"success": False, "message": "Invalid exit request. Please scan again."}

    try:
        lab_id, student_id, day, device_id = payload.split(":")
    except ValueError:
        return {"success": False, "message": "Invalid exit request. Please scan again."}
    if int(device_id) != (device.pk if device is not None else 0):
        return {"success": False, "message": "Invalid exit request. Please scan again."}
    if day != date.today().isoformat():
        return {"success": False, "message": "Exit timed out. Please scan again."}

    with transaction.atomic():
        lab = (LabAttendance.objects.select_for_update()
               .select_related("student")
               .filter(pk=lab_id, student_id=student_id).first())
        if lab is None:
            return {"success": False, "message": "Lab session not found. Please scan again."}
        if lab.check_out_time is not None:
            return {"success": False, "message": "Your AI Lab session for today is already complete."}
        if _minutes_since(lab.check_in_time) < settings.LAB_MIN_SESSION_MINUTES:
            return {"success": False, "message": "It is too early to exit the AI Lab."}
        lab.check_out_time = timezone.localtime().time()
        lab.save(update_fields=["check_out_time"])

    return {
        "success": True,
        "action": "check_out",
        "message": f"Checked out. Lab time: {lab.duration_minutes} min.",
        "student": lab.student,
        "duration": lab.duration_minutes,
    }
