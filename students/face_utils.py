import cv2
import numpy as np

from insightface.app import FaceAnalysis


from django.conf import settings


# Load the model only once when Django starts. This single instance is shared
# by student registration and by attendance matching (attendance.face_matcher).
#
# Only the detection and recognition models are loaded: buffalo_l also ships
# age/gender and 2D/3D landmark models that this app never uses, and running
# them added ~150 ms to every scan.
app = FaceAnalysis(
    name="buffalo_l",
    allowed_modules=["detection", "recognition"],
    providers=["CPUExecutionProvider"]
)

_det = getattr(settings, "FACE_DETECTION_SIZE", 640)

app.prepare(
    ctx_id=0,
    det_size=(_det, _det)
)


def _warm_up():
    """
    Run both models once at startup. ONNX Runtime does its slow first-run
    setup on the first call, which otherwise lands on the first student to
    scan after every restart (measured ~1.5 s instead of ~0.5 s).
    """
    try:
        # A real photo bundled with insightface, so the whole path runs:
        # detection, face alignment and recognition.
        from insightface.data import get_image
        sample = cv2.resize(get_image("t1"), (640, 480))
    except Exception:
        sample = np.zeros((480, 640, 3), dtype=np.uint8)

    try:
        app.get(sample)
    except Exception:
        pass   # warm-up is best effort; never block startup


_warm_up()


def extract_face_data(image_path):
    """
    Detect exactly one face and return:
    - success
    - message
    - embedding
    """

    image = cv2.imread(str(image_path))

    if image is None:
        return {
            "success": False,
            "message": "Unable to read image."
        }

    faces = app.get(image)

    if len(faces) == 0:
        return {
            "success": False,
            "message": "No face detected."
        }

    if len(faces) > 1:
        return {
            "success": False,
            "message": "Multiple faces detected."
        }

    face = faces[0]

    embedding = face.embedding.tolist()

    return {
        "success": True,
        "message": "Face verified.",
        "embedding": embedding
    }