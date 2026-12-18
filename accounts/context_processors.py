from django.conf import settings


def app_display_name(request):
    """Expose the application's display name to every template."""
    return {"APP_DISPLAY_NAME": settings.APP_DISPLAY_NAME}


def app_build(request):
    """Short git commit of the running code (shown in kiosk timing logs)."""
    from attendance.timing import BUILD_ID
    return {"APP_BUILD": BUILD_ID}
