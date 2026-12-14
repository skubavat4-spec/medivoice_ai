from django.contrib import admin
from django.urls import path
from .views import (
    about,
    app_entry_view,
    assistant_api,
    contact_view,
    download_report_pdf,
    download_visit_pdf,
    home,
    login_view,
    logout_view,
    patient_profile,
    register_view,
    root_view,
    services,
    staff_register_view,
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
    path('login/', login_view, name='login'),
    path('register/', register_view, name='register'),
    path('staff-register/<str:token>/', staff_register_view, name='staff_register'),
    path('logout/', logout_view, name='logout'),
    path('dashboard/', admin_dashboard, name='admin_dashboard'),
    path('receptionist/', receptionist_dashboard, name='receptionist_dashboard'),
    path('doctor/', doctor_dashboard, name='doctor_dashboard'),
]
