"""
Per-scan timing for face attendance.

Every scan gets a short scan_id. The server logs how long each step took
(logger "attendance.timing") and returns the same numbers to the browser,
which prints them in its console and posts its own side (photo encoding,
upload/round trip) back to /attendance/scan-timing/ so tablet scans can be
diagnosed from the server log alone.
"""
import logging
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger("attendance.timing")


def _read_build_id():
    """
    Short git commit of the running code (read once at startup), so each log
    line shows which version handled the scan. The deploy does
    `git reset --hard origin/main`, so .git is present on the server.
    """
    try:
        git_dir = Path(__file__).resolve().parent.parent / ".git"
        head = (git_dir / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head[:7]
        ref = head.split(" ", 1)[1].strip()
        ref_file = git_dir / ref
        if ref_file.exists():
            return ref_file.read_text().strip()[:7]
        packed = git_dir / "packed-refs"
        if packed.exists():
            for line in packed.read_text().splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0][:7]
    except OSError:
        pass
    return "unknown"


BUILD_ID = _read_build_id()


def proxy_queue_ms(request):
    """
    How long the request waited between reaching the web server (nginx /
    Apache) and reaching Django, i.e. waiting for a free gunicorn worker.
    Needs the proxy to stamp the arrival time, e.g. in nginx:
        proxy_set_header X-Request-Start "t=${msec}";
    Returns None when the header is absent or unusable.
    """
    raw = request.META.get("HTTP_X_REQUEST_START", "")
    if not raw:
        return None
    try:
        value = float(raw.split("=", 1)[-1].strip())
    except ValueError:
        return None
    if value > 1e14:        # microseconds
        value /= 1e6
    elif value > 1e11:      # milliseconds
        value /= 1e3
    queued = (time.time() - value) * 1000
    if not 0 <= queued <= 600_000:
        return None         # clocks disagree or bad header
    return round(queued, 1)


class ScanTimer:

    def __init__(self, kind):
        self.kind = kind                    # "attendance" or "lab"
        self.scan_id = uuid.uuid4().hex[:8]
        self.steps = {}                     # step name -> ms
        self.notes = {}                     # extra facts for the log only
        self._start = time.perf_counter()

    @contextmanager
    def step(self, name):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.steps[name] = round((time.perf_counter() - start) * 1000, 1)

    def note(self, key, value):
        """Record a fact for the server log (never sent to the browser)."""
        self.notes[key] = value

    @property
    def total_ms(self):
        return round((time.perf_counter() - self._start) * 1000, 1)

    def _with_other(self):
        """Steps plus 'other': time not covered by a named step
        (attendance rules, holiday checks, saving the record)."""
        total = self.total_ms
        other = round(max(total - sum(self.steps.values()), 0.0), 1)
        return total, {**self.steps, "other": other}

    def as_dict(self):
        total, steps = self._with_other()
        return {"scan_id": self.scan_id, "server_total_ms": total, **steps}

    def log(self, outcome, image_kb=None):
        total, steps = self._with_other()
        parts = " ".join(f"{k}={v}ms" for k, v in steps.items())
        size = f" image={image_kb}KB" if image_kb is not None else ""
        notes = "".join(f" {k}={v}" for k, v in self.notes.items())
        logger.info(
            "scan %s [%s] build=%s server_total=%sms %s%s%s outcome=%r",
            self.scan_id, self.kind, BUILD_ID, total, parts, size, notes, outcome,
        )


# Client-reported fields accepted by the scan-timing endpoint (all numbers).
CLIENT_FIELDS = (
    "hold_still_ms",    # person detected -> photo taken
    "encode_ms",        # canvas -> image data URL
    "round_trip_ms",    # request sent -> JSON parsed (upload + server + download)
    "upload_ms",        # request sent -> photo fully uploaded
    "response_ms",      # photo uploaded -> reply received (server + download)
    # Resource Timing phases of the scan request (exact, from the browser):
    "queued_in_browser_ms",
    "dns_ms",
    "connect_ms",       # TCP + HTTPS setup; 0 when an open connection was reused
    "tls_ms",
    "first_byte_ms",    # request sent -> first byte of reply (upload + queue + server)
    "download_ms",
    "new_connection",   # 1 = had to open a new connection for this scan
    "image_kb",
    "video_w",
    "video_h",
)


DEVICES = ("ipad", "iphone", "android", "desktop")


def log_client_timing(scan_id, data):
    parts = []
    for field in CLIENT_FIELDS:
        try:
            value = float(data.get(field, ""))
        except (TypeError, ValueError):
            continue
        value = max(0.0, min(value, 10_000_000.0))
        parts.append(f"{field}={value:g}")

    # iPad Safari reports a Mac user agent, so the page detects the device.
    device = data.get("device") if data.get("device") in DEVICES else "unknown"

    # Which version of the page the tablet is running; a mismatch means it is
    # showing an old cached copy and needs a reload.
    page_build = data.get("page_build", "")
    if not re.fullmatch(r"[0-9a-f]{7}|unknown", page_build or ""):
        page_build = "missing"
    if page_build != BUILD_ID:
        page_build += " (STALE PAGE - reload the tablet)"
    parts.append(f"page_build={page_build}")

    logger.info("scan %s [client:%s] %s", scan_id, device, " ".join(parts))
