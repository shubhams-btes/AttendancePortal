from django.urls import path

from .views import (
    AttendanceView,
    OOListCreateView, 
    OODeleteView,
    HolidayAdminListView,
    HolidayAdminView, 
    HolidayDeleteView,
    LabAttendanceView,
    LabExitView,
    LabSetupView,
    ScanTimingView,
)

app_name = "attendance"

urlpatterns = [

    path(
        "",
        AttendanceView.as_view(),
        name="attendance"
    ),
    path("oo/", OOListCreateView.as_view(), name="oo_manage"),
    path("oo/<int:pk>/delete/", OODeleteView.as_view(), name="oo_delete"),
    path("holiday_list/", HolidayAdminListView.as_view(), name="holiday_admin_list"),
    path("holidays/", HolidayAdminView.as_view(), name="holiday_admin"),
    path("holidays/<int:pk>/delete/", HolidayDeleteView.as_view(), name="holiday_delete"),
    path("lab/", LabAttendanceView.as_view(), name="lab_attendance"),
    path("lab/exit/", LabExitView.as_view(), name="lab_exit"),
    path("lab/setup/<str:token>/", LabSetupView.as_view(), name="lab_setup"),
    path("scan-timing/", ScanTimingView.as_view(), name="scan_timing"),
]