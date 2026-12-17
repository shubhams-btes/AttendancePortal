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