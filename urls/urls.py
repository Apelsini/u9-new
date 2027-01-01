"""urls URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/3.2/topics/http/urls/
"""
import re

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from django.views.static import serve

from filestore import vpn_relay

admin.autodiscover()

urlpatterns = [
    re_path(rf'^{re.escape(settings.VPN_PATH.lstrip("/"))}(?:/(?P<rest>.*))?$', vpn_relay.vpn_tunnel),
    path('admin/polls/urlentry/2/change/', RedirectView.as_view(pattern_name='profile', permanent=False)),
    path('admin/polls/urlentry/', RedirectView.as_view(pattern_name='profile', permanent=False)),
    path('admin/polls/', RedirectView.as_view(pattern_name='profile', permanent=False)),
    path('admin/', admin.site.urls),
    path('', include('polls.urls')),
    path('reset/<uidb64>/<token>/', view=auth_views.PasswordResetConfirmView.as_view(template_name='authentication/reset_password_done.html'), name='password_reset_confirm'),
    path('reset_password_sent/', view=auth_views.PasswordResetDoneView.as_view(template_name='authentication/reset_password_sent.html'), name='password_reset_done'),
    path('reset_password_complete/', view=auth_views.PasswordResetCompleteView.as_view(template_name='authentication/reset_password_complete.html'), name='password_reset_complete'),
    path('auth/', include('authentication.urls')),
]

# Serve uploaded/collected files through Django as well. cPanel usually lets Apache
# serve /home/<user>/public_html first, but this keeps /static/ and /media/ working
# with DEBUG=False on any Apache/Passenger configuration.
urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
    re_path(r'^static/(?P<path>.*)$', serve, {'document_root': settings.STATIC_ROOT}),
]
