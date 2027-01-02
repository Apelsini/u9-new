from django.urls import path
from . import views
from . import media as polls_media
from filestore import views as filestore_views
from filestore import photo_views, torrent_device_views, torrent_views, translator_views, vpn_views
from filestore import media_views
#limit class views
from django.contrib.auth.decorators import login_required
from django.urls import reverse_lazy

app_name = 'polls'
urlpatterns = [
    # File sharing (tool 03) and its u9.by/3/<hash> short links
    path('tools/fileshare/', view=filestore_views.fileshare, name='fileshare'),
    path('tools/translator/', view=translator_views.translator_page, name='translator'),
    path('tools/translator/text/', view=translator_views.translator_text, name='translator_text'),
    path('tools/translator/upload/', view=translator_views.translator_upload, name='translator_upload'),
    path('tools/translator/status/', view=translator_views.translator_status, name='translator_status'),
    path('tools/translator/web/', view=translator_views.translator_website, name='translator_website'),
    path('tools/translator/jobs/<int:pk>/delete/', view=translator_views.translator_delete, name='translator_delete'),
    path('tools/vpn/', view=vpn_views.vpn_page, name='vpn'),
    path('tools/vpn/config/', view=vpn_views.vpn_config, name='vpn_config'),
    path('tools/vpn/rotate/', view=vpn_views.vpn_rotate, name='vpn_rotate'),
    path('tools/vpn/feed/<str:token>/', view=vpn_views.vpn_feed, name='vpn_feed'),
    path('tools/restore/', view=photo_views.restore_page, name='restore'),
    path('tools/restore/upload/', view=photo_views.restore_upload, name='restore_upload'),
    path('tools/restore/<int:pk>/status/', view=photo_views.restore_status, name='restore_status'),
    path('tools/restore/<int:pk>/run/<str:kind>/', view=photo_views.restore_run, name='restore_run'),
    path('tools/restore/<int:pk>/file/<str:kind>/', view=photo_views.restore_file, name='restore_file'),
    path('tools/restore/<int:pk>/delete/', view=photo_views.restore_delete, name='restore_delete'),
    path('tools/torrent/', view=torrent_views.torrent_page, name='torrent'),
    path('tools/torrent/status/', view=torrent_views.torrent_status, name='torrent_status'),
    path('tools/torrent/upload/', view=torrent_views.torrent_upload, name='torrent_upload'),
    path('tools/torrent/jobs/<int:pk>/toggle/', view=torrent_views.torrent_toggle, name='torrent_toggle'),
    path('tools/torrent/jobs/<int:pk>/move/<str:direction>/', view=torrent_views.torrent_move, name='torrent_move'),
    path('tools/torrent/jobs/<int:pk>/retry/', view=torrent_views.torrent_retry, name='torrent_retry'),
    path('tools/torrent/jobs/<int:pk>/delete/', view=torrent_views.torrent_delete, name='torrent_delete'),
    path('tools/torrent/jobs/<int:pk>/file/', view=media_views.torrent_file_download, name='torrent_file'),
    path('tools/torrent/device/ping/', view=torrent_device_views.device_ping, name='torrent_device_ping'),
    path('tools/torrent/device/jobs/', view=torrent_device_views.device_jobs, name='torrent_device_jobs'),
    path('tools/torrent/device/jobs/<int:pk>/files/', view=torrent_device_views.device_job_files, name='torrent_device_job_files'),
    path('tools/torrent/device/jobs/<int:pk>/file/', view=torrent_device_views.device_file, name='torrent_device_file'),
    path('tools/torrent/device/jobs/<int:pk>/progress/', view=torrent_device_views.device_progress, name='torrent_device_progress'),
    path('tools/torrent/device/jobs/<int:pk>/done/', view=torrent_device_views.device_done, name='torrent_device_done'),
    path('tools/fileshare/<int:pk>/auto-delete/', view=filestore_views.fileshare_toggle, name='fileshare_toggle'),
    path('tools/fileshare/<int:pk>/delete/', view=filestore_views.fileshare_delete, name='fileshare_delete'),
    path('3/<str:token>/play/', view=media_views.fileshare_play, name='fileshare_play'),
    path('3/<str:token>/media/', view=media_views.fileshare_media_stream, name='fileshare_media_stream'),
    path('3/<str:token>/convert/', view=media_views.fileshare_media_convert, name='fileshare_media_convert'),
    path('3/<str:token>/', view=filestore_views.fileshare_download, name='fileshare_download'),
    path('tools/torrent/jobs/<int:pk>/play/', view=media_views.torrent_media_play, name='torrent_media_play'),
    path('tools/torrent/jobs/<int:pk>/media/', view=media_views.torrent_media_stream, name='torrent_media_stream'),
    path('tools/torrent/jobs/<int:pk>/convert/', view=media_views.torrent_media_convert, name='torrent_media_convert'),
    path('qr/<str:short_code>.png', view=polls_media.qr_code_image, name='qr_code'),
    path('a/<int:pk>/snapshot.png', view=polls_media.snapshot_image, name='snapshot_image'),
    path('', view=views.IndexView.as_view(), name='index'),
    path('a/new/', view=login_required(views.create_urls, login_url=reverse_lazy('auth:login')), name='new'),#views.create_urls
    path('a/update/<int:pk>/', view=views.update_urlentry, name="update"),
    path('a/delete/<int:pk>/', view=login_required(views.DeleteUrlentry.as_view(), login_url=reverse_lazy('auth:login')), name='delete'),
    path('details/<int:pk>/', view=login_required(views.DetailView.as_view(), login_url=reverse_lazy('auth:login')), name='detail'),
    path('a/<int:pk>/results/', view=login_required(views.results_urlentry, login_url=reverse_lazy('auth:login')), name='results'),
    path('a/<int:pk>/results/get', view=views.ClicksView.as_view(), name='get'),
    path('a/<int:pk>/results/get/<str:datefrom>/<str:dateto>/', views.get_urlentry_count, name='get_urlentry_count'),
    #old links redirects
    path('polls/<int:pk>/results/', view=login_required(views.results_urlentry, login_url=reverse_lazy('auth:login')),
         name='results'),
    path('polls/<int:pk>/results/get', view=views.ClicksView.as_view(), name='get'),
    path('polls/<int:pk>/results/get/<str:datefrom>/<str:dateto>/', views.get_urlentry_count, name='get_urlentry_count'),
    path('a/apps', view=views.AppsView.as_view(), name='apps'),
    path('a/webchecker', view=login_required(views.webchecker, login_url=reverse_lazy('auth:login')), name='webchecker'),
    path('a/webchecker/add', view=login_required(views.webchecker_add, login_url=reverse_lazy('auth:login')),
         name='webcheckeradd'),
    path('a/webchecker/editdelete/<int:pk>', view=login_required(views.webchecker_editdelete, login_url=reverse_lazy('auth:login')),
         name='webcheckereditdelete'),
    path('a/webchecker/delete/<int:pk>',
         view=login_required(views.webchecker_delete, login_url=reverse_lazy('auth:login')),
         name='webcheckerdelete'),
    #path('m/<str:hash>/<str:hash>/', view=views.add_lead_and_redirect, name='msgnosubj'),
    #path('m/<str:hash>/<str:hash>/<str:hash>/', view=views.add_lead_and_redirect, name='msgsubj'),
    #path('notify/donotify', view=views.NotifyView.as_view(), name='donotify'),
    path('tools/<slug:slug>/', view=views.tool_page, name='tool'),
    path('<str:hash>/', view=views.add_lead_and_redirect, name='short'),
]
