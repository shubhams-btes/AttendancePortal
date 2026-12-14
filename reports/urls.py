from django.urls import path

from .views import (
    LabMonthlyReportView,
    ReportsHomeView,
    DailyAttendanceView,
    MonthlyAttendanceView,
    BatchAttendanceView,
    StudentHistoryView,
    ExportMonthlyAttendanceView,
    LabDailyReportView,
    LabMonthlyReportView
)

app_name = "reports"

urlpatterns = [

    path(
        "",
        ReportsHomeView.as_view(),
        name="reports_home",
    ),

    path(
        "daily/",
        DailyAttendanceView.as_view(),
        name="daily",
    ),

    path(
        "monthly/",
        MonthlyAttendanceView.as_view(),
        name="monthly",
    ),

    path(
        "batch/",
        BatchAttendanceView.as_view(),
        name="batch",
    ),

    path(
        "student/",
        StudentHistoryView.as_view(),
        name="student",
    ),
    path("monthly/export/", ExportMonthlyAttendanceView.as_view(), name="monthly_export"),
    path("lab/daily/", LabDailyReportView.as_view(), name="lab_daily"),
    path("lab/monthly/", LabMonthlyReportView.as_view(), name="lab_monthly"),
]