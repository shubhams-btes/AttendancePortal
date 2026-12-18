import threading
from contextlib import contextmanager

import cv2
from django.conf import settings
import numpy as np
from django.db.models import Count, Max

from insightface.app.common import Face

from students.face_utils import app
from students.models import FaceProfile, Student


# ==========================================================
# In-memory gallery of registered faces
# ==========================================================
#
# Matching used to load every verified FaceProfile from the database, decode
# its JSON embedding and compare it in a Python loop on EVERY scan, so scan
# time grew with every registered student. Now all embeddings are kept in one
# normalised NumPy matrix and compared with a single matrix multiplication.
#
# The matrix is rebuilt only when the verified profiles change. Each scan runs
# one cheap aggregate query (count + latest updated_at) to detect that, so a
# change made by any worker process (approval, re-registration, deletion) is
# picked up on that process's next scan.

_lock = threading.Lock()
_gallery = {
    "stamp": None,          # (count, latest updated_at) the matrix was built from
    "matrix": None,         # (N, 512) float32, rows L2-normalised
    "student_ids": None,    # (N,) student id for each row
}


def _verified_profiles():
    return FaceProfile.objects.filter(is_verified=True)


def _current_stamp():
    agg = _verified_profiles().aggregate(n=Count("id"), latest=Max("updated_at"))
    return (agg["n"], agg["latest"])


def _build_gallery(stamp):
    rows = list(_verified_profiles().values_list("student_id", "face_encoding"))

    if not rows:
        _gallery.update(stamp=stamp, matrix=None, student_ids=None)
        return

    student_ids = np.array([sid for sid, _ in rows], dtype=np.int64)
    matrix = np.asarray([enc for _, enc in rows], dtype=np.float32)

    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    matrix /= norms

    _gallery.update(stamp=stamp, matrix=matrix, student_ids=student_ids)


def _get_gallery():
    stamp = _current_stamp()

    if _gallery["stamp"] != stamp:
        with _lock:
            if _gallery["stamp"] != stamp:   # another thread may have rebuilt it
                _build_gallery(stamp)

    return _gallery["matrix"], _gallery["student_ids"]


def invalidate_gallery():
    """Force a rebuild on the next scan in this process (used by tests)."""
    with _lock:
        _gallery.update(stamp=None, matrix=None, student_ids=None)


# ==========================================================
# Recognition
# ==========================================================

def _detect_faces(image):
    """
    Detection only. insightface's app.get() also computes a recognition
    embedding for EVERY face it finds (including people in the background)
    before we pick one; doing detection here and embedding just the chosen
    face saves ~50-100 ms per extra face.
    """
    bboxes, kpss = app.det_model.detect(image, max_num=0, metric="default")
    faces = []
    for i in range(bboxes.shape[0]):
        faces.append(Face(
            bbox=bboxes[i, 0:4],
            kps=kpss[i] if kpss is not None else None,
            det_score=bboxes[i, 4],
        ))
    return faces


def _embed(image, face):
    """Recognition embedding for one detected face (aligned via its keypoints)."""
    existing = getattr(face, "embedding", None)
    if existing is not None:
        return existing          # already computed (e.g. by a caller or test)
    app.models["recognition"].get(image, face)
    return face.embedding


def _face_area(face):
    x1, y1, x2, y2 = face.bbox[:4]
    return max(float(x2 - x1), 0.0) * max(float(y2 - y1), 0.0)


def _pick_face(faces):
    """
    The student stands close to the kiosk, so their face is the biggest in the
    frame. Use it when it is clearly bigger (by FACE_DOMINANT_RATIO in area)
    than every other face, so people in the background don't block the scan.
    Returns None when two faces are similar in size (genuinely ambiguous).
    """
    if len(faces) == 1:
        return faces[0]

    ranked = sorted(faces, key=_face_area, reverse=True)
    ratio = getattr(settings, "FACE_DOMINANT_RATIO", 2.0)

    if _face_area(ranked[0]) >= ratio * _face_area(ranked[1]):
        return ranked[0]

    return None


class _NullTimer:
    """Stand-in when the caller doesn't want timings."""

    @contextmanager
    def step(self, name):
        yield

    def note(self, key, value):
        pass


def recognize_face(image_path, threshold=0.65, timer=None):
    """
    Compare the captured image with all registered students.

    Returns:
        success
        student
        confidence
        message
    """

    timer = timer or _NullTimer()

    with timer.step("read_image"):
        image = cv2.imread(str(image_path))

    if image is None:

        return {
            "success": False,
            "retry": True,
            "message": "Unable to read image."
        }

    with timer.step("detect"):
        faces = _detect_faces(image)

    if len(faces) == 0:

        return {
            "success": False,
            "retry": True,
            "message": "No face detected."
        }

    timer.note("faces", len(faces))
    face = _pick_face(faces)

    if face is None:

        return {
            "success": False,
            "retry": True,
            "message": "Multiple faces detected."
        }

    with timer.step("embed"):
        embedding = _embed(image, face).astype(np.float32)
    embedding_norm = np.linalg.norm(embedding)

    with timer.step("load_gallery"):
        matrix, student_ids = _get_gallery()

    if matrix is None or embedding_norm == 0:
        return {"success": False, "retry": False, "message": "Face not recognized."}

    # Cosine similarity against every registered face at once.
    with timer.step("compare"):
        similarities = matrix @ (embedding / embedding_norm)
        best = int(np.argmax(similarities))
        best_similarity = float(similarities[best])

    # Server log only: how close the nearest registered face was. Just under
    # the threshold = lighting/threshold issue; far below = not registered.
    timer.note("best_match", f"{best_similarity:.3f}")
    timer.note("best_student_id", int(student_ids[best]))

    if best_similarity < threshold:
        return {"success": False, "retry": False, "message": "Face not recognized."}

    with timer.step("fetch_student"):
        best_student = (
            Student.objects.select_related("batch")
            .filter(pk=int(student_ids[best]))
            .first()
        )

    if best_student is None:
        # Student was deleted since the gallery was built.
        return {"success": False, "retry": False, "message": "Face not recognized."}

    return {
        "success": True,
        "student": best_student,
        "confidence": round(best_similarity * 100, 2),
    }
