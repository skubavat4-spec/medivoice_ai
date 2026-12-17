from django.contrib import admin
from django.urls import path
from .views import (
    about,
    app_entry_view,
    assistant_api,
    cancel_otp_view,
    contact_view,
    cron_appointment_reminders_view,
    download_report_pdf,
    download_visit_pdf,
    forgot_password_view,
    home,
    login_view,
    logout_view,
    patient_profile,
    register_view,
    request_change_email_view,
    root_view,
    services,
    staff_register_view,
    verify_otp_view,
)
from .dashboard_views import admin_dashboard
from .receptionist_views import receptionist_dashboard
from .doctor_views import doctor_dashboard, serve_user_avatar

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', root_view, name='root'),
    path('app/', app_entry_view, name='app_entry'),
    path('home/', home, name='home'),
    path('about/', about, name='about'),
    path('services/', services, name='services'),
    path('contact/', contact_view, name='contact'),
    path('profile/', patient_profile, name='patient_profile'),
    path('visits/<int:visit_id>/pdf/', download_visit_pdf, name='download_visit_pdf'),
    path('reports/<int:report_id>/download/', download_report_pdf, name='download_report_pdf'),
    path('avatar/<int:user_id>/', serve_user_avatar, name='serve_user_avatar'),
    path('api/assistant/', assistant_api, name='assistant_api'),
    path('api/cron/appointment-reminders/', cron_appointment_reminders_view, name='cron_appointment_reminders'),
    path('login/', login_view, name='login'),
    path('register/', register_view, name='register'),
    path('staff-register/<str:token>/', staff_register_view, name='staff_register'),
    path('verify-otp/', verify_otp_view, name='verify_otp'),
    path('cancel-otp/', cancel_otp_view, name='cancel_otp'),
    path('forgot-password/', forgot_password_view, name='forgot_password'),
    path('change-email/', request_change_email_view, name='request_change_email'),
    path('logout/', logout_view, name='logout'),
    path('dashboard/', admin_dashboard, name='admin_dashboard'),
    path('receptionist/', receptionist_dashboard, name='receptionist_dashboard'),
    path('doctor/', doctor_dashboard, name='doctor_dashboard'),
]
