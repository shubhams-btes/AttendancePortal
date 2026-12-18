"""
Per-scan timing for face attendance.

Every scan gets a short scan_id. The server logs how long each step took
(logger "attendance.timing") and returns the same numbers to the browser,
which prints them in its console and posts its own side (photo encoding,
upload/round trip) back to /attendance/scan-timing/ so tablet scans can be
diagnosed from the server log alone.
"""
import logging
import time
import uuid
from contextlib import contextmanager

logger = logging.getLogger("attendance.timing")


class ScanTimer:

    def __init__(self, kind):
        self.kind = kind                    # "attendance" or "lab"
        self.scan_id = uuid.uuid4().hex[:8]
        self.steps = {}                     # step name -> ms
        self._start = time.perf_counter()

    @contextmanager
    def step(self, name):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.steps[name] = round((time.perf_counter() - start) * 1000, 1)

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
        logger.info(
            "scan %s [%s] server_total=%sms %s%s outcome=%r",
            self.scan_id, self.kind, total, parts, size, outcome,
        )


# Client-reported fields accepted by the scan-timing endpoint (all numbers).
CLIENT_FIELDS = (
    "hold_still_ms",    # person detected -> photo taken
    "encode_ms",        # canvas -> image data URL
    "round_trip_ms",    # fetch sent -> JSON parsed (upload + server + download)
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
    logger.info("scan %s [client:%s] %s", scan_id, device, " ".join(parts))
