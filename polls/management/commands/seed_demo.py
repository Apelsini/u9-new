"""Fill the local SQLite database with dummy desk data for design previews.

Usage (local development only):

    DEBUG=1 DB_ENGINE=sqlite3 DB_NAME=db.sqlite3 python manage.py seed_demo

Creates three users, all with the password ``demo1234``:

    admin  — superuser: opens the gear menu, Users page and Django admin
    casey  — Customer (is_staff): author of most sample links
    demo   — regular user: author of a few sample links

Links, clicks and web-check records that belong to these accounts are
replaced on every run, so the command is safe to re-run. Never run it
against production data.
"""
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from django.utils import timezone

from polls.models import Leads, Urlentry, Webrecords
from filestore import services as filestore_services
from filestore.models import DownloadLog, StoredFile

DEMO_PASSWORD = 'demo1234'

USERS = [
    # username, email, is_staff (Customer), is_superuser
    ('admin', 'admin@u9.by', True, True),
    ('casey', 'casey@comiccamp.example', True, False),
    ('demo', 'demo@u9.by', False, False),
]

# (author, destination url, short code, availability state, days ago created, partner ads)
LINKS = [
    ('casey', 'https://comiccamp.example/spring-release?utm_source=desk&utm_campaign=launch', 'aBc7', 'always', 12, ''),
    ('demo', 'https://github.com/u9by/desk-toolkit/releases/tag/v2.4.0', 'K9m2p', 'always', 9, ''),
    ('casey', 'https://docs.u9.by/webchecker/response-codes#notify', 'xT4', 'always', 8, ''),
    ('demo', 'https://developer.mozilla.org/en-US/docs/Web/HTTP/Status', 'hT7p2', 'always', 6, ''),
    ('casey', 'https://ink-and-paper.example/zine/issue-09/preview', 'Z1ne', 'premiere', 2, ''),
    ('casey', 'https://old-portfolio.example/2019-showreel', 'oLd99', 'deprecated', 21, ''),
    ('demo', 'https://www.python.org/downloads/release/python-3130/', 'Py313', 'always', 5, ''),
    ('casey', 'https://partner.example/banner-728x90.png', 'aD5', 'always', 4, 'https://partner.example/frame'),
    ('demo', 'https://habr.com/en/articles/000000/', 'R3ad', 'always', 3, ''),
    ('casey', 'https://comic-fonts.example/collection/lettering-2026', 'f0nt', 'ongoing', 6, ''),
    ('casey', 'https://shop.example/prints/desk-tools-poster', 'Po5t', 'always', 7, ''),
    ('demo', 'https://news.ycombinator.com/item?id=00000000', 'yC9zz', 'always', 2, ''),
    ('casey', 'https://registry.example/status/incidents/42', 'S7at', 'always', 1, ''),
    ('demo', 'https://docs.djangoproject.com/en/4.2/ref/templates/', 'dJ4', 'always', 10, ''),
    ('casey', 'https://comiccamp.example/summer-workshop', 'w0rk', 'premiere', 1, ''),
    ('casey', 'https://press.example/review/desk-toolkit', 'P2rs', 'always', 0, ''),
    ('demo', 'https://u9.by/', 'u9', 'always', 0, ''),
]

# (author, url, polling frequency code, notify, 1xx, 2xx, 3xx, 4xx, 5xx)
WEBRECORDS = [
    ('demo', 'https://u9.by/', '7', True, False, False, False, True, False),
    ('demo', 'https://docs.u9.by/', '3', True, False, True, False, True, True),
    ('demo', 'https://github.com/u9by/desk-toolkit', '1', False, False, True, False, True, True),
    ('casey', 'https://comiccamp.example/', '2', True, False, True, True, True, True),
    ('casey', 'https://ink-and-paper.example/', '5', True, False, False, False, True, False),
    ('casey', 'https://partner.example/', '10', False, False, False, False, True, False),
]

HOSTS = ['comiccamp.example', 'news.ycombinator.com', 't.me', 'vk.com', 'habr.com', 'reddit.com']
LOCATIONS = ['Germany', 'United States', 'Poland', 'Netherlands', 'Russian Federation', 'Japan', 'not found']
IPS = ['203.0.113.24', '198.51.100.77', '192.0.2.18', '203.0.113.201', '198.51.100.9', '192.0.2.140']
DEVICES = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/17.2',
    'Mozilla/5.0 (X11; Linux x86_64) Firefox/128.0',
    'Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/131.0 Mobile',
    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Safari/604.1',
]

CRON_LOG_LINES = [
    '2026-12-27 09:00:03  pass started: 6 websites queued',
    '2026-12-27 09:00:05  u9.by                      -> 200 OK (0.21 s)',
    '2026-12-27 09:00:06  docs.u9.by                 -> 200 OK (0.34 s)',
    '2026-12-27 09:00:08  github.com/u9by/desk-toolkit -> 200 OK (0.52 s)',
    '2026-12-27 09:00:09  comiccamp.example          -> 200 OK (0.18 s)',
    '2026-12-27 09:00:11  ink-and-paper.example      -> 503 Service Unavailable -> notification queued (telegram)',
    '2026-12-27 09:00:12  partner.example            -> 301 Moved Permanently (ignored: 3xx not watched)',
    '2026-12-27 09:00:12  pass finished: 1 notification queued, 0 errors',
]

ROBOT_LOG_LINES = [
    '2026-12-26 22:10:41  lookup 203.0.113.24 -> Germany (cache miss, 310 ms)',
    '2026-12-26 22:10:42  lookup 198.51.100.77 -> United States (cache miss, 285 ms)',
    '2026-12-27 08:14:02  lookup 192.0.2.18 -> Poland (cache hit)',
    '2026-12-27 08:14:02  lookup 203.0.113.201 -> Netherlands (cache miss, 342 ms)',
]

# (author, filename, content bytes, hours ago uploaded, auto_delete, download IPs)
FILES = [
    ('casey', 'press-kit-2026.txt', b'U9 desk press kit - demo content.\n', 3, True,
     ['203.0.113.24', '198.51.100.77', '203.0.113.24']),
    ('casey', 'comic-scripts-v2.txt', b'Episode 1: the paperclip strikes back.\n', 20, True,
     ['192.0.2.18']),
    ('casey', 'ink-swatches.txt', b'Swatches kept on the desk until further notice.\n', 40, False, []),
]


class Command(BaseCommand):
    help = 'Fill the local SQLite database with dummy desk data (links, clicks, web checks, demo users).'

    def handle(self, *args, **options):
        now = timezone.now()
        base_dir = Path(settings.BASE_DIR)

        users = {}
        for username, email, is_staff, is_superuser in USERS:
            user = User.objects.filter(username=username).first()
            if user is None:
                if is_superuser:
                    user = User.objects.create_superuser(username, email, DEMO_PASSWORD)
                else:
                    user = User.objects.create_user(username, email, DEMO_PASSWORD)
            user.email = email
            user.is_staff = is_staff
            user.is_superuser = is_superuser
            user.save()
            profile = user.profile
            profile.email1 = email
            profile.email1cb = True
            profile.telegram1 = '123456:demo-bot-token'
            profile.telegram1chat_id = '404404'
            profile.telegram1cb = username != 'demo'
            profile.save()
            users[username] = user

        Urlentry.objects.filter(author__in=list(users.values())).delete()
        Webrecords.objects.filter(author__in=list(users.values())).delete()

        entries = []
        for url_id, (author, url, short, state, days_ago, partner_ads) in enumerate(LINKS):
            created = now - timedelta(days=days_ago, hours=2)
            if state == 'premiere':
                available_from = now + timedelta(days=3)
                available_to = now + timedelta(days=5)
            elif state == 'deprecated':
                available_from = now - timedelta(days=14)
                available_to = now - timedelta(days=1)
            elif state == 'ongoing':
                available_from = now - timedelta(days=2)
                available_to = now + timedelta(days=7)
            else:
                available_from = created
                available_to = created

            entry = Urlentry.objects.create(
                author=users[author],
                url_text=url,
                url_id=url_id,
                url_short=short,
                snapshot='https://api.screenshotmachine.com?key=7a0150&url=' + url + '&dimension=1024x768',
                qr_code='https://api.qrserver.com/v1/create-qr-code/?size=150x150&data=' + url,
                datetime_available_from=available_from,
                datetime_available_to=available_to,
                partner_ads=partner_ads,
            )
            Urlentry.objects.filter(pk=entry.pk).update(create_date=created)
            entries.append(entry)

        # Dummy clicks for the first group of links; state-dependent links stay quiet.
        click_counts = [14, 9, 7, 6, 0, 4, 8, 3, 0, 5, 2, 0, 1, 3, 0, 0, 2]
        leads_total = 0
        for entry, count in zip(entries, click_counts):
            for k in range(count):
                lead = Leads.objects.create(
                    urlentry=entry,
                    follower_info=HOSTS[(k + entry.url_id) % len(HOSTS)],
                    follower_os_info=DEVICES[(k * 2 + entry.url_id) % len(DEVICES)],
                    follower_fromwhere=IPS[(k + entry.url_id) % len(IPS)],
                    location=LOCATIONS[(k + entry.url_id * 3) % len(LOCATIONS)],
                )
                follow_date = now - timedelta(
                    days=(k + entry.url_id) % 7,
                    hours=(k * 5 + 1) % 23,
                    minutes=(k * 17) % 60,
                )
                Leads.objects.filter(pk=lead.pk).update(follow_date=follow_date)
                leads_total += 1

        for author, url, frequency, notify, c100, c200, c300, c400, c500 in WEBRECORDS:
            Webrecords.objects.create(
                author=users[author],
                websites='U9',
                url=url,
                polling_frequency=frequency,
                notifycb=notify,
                code100cb=c100,
                code200cb=c200,
                code300cb=c300,
                code400cb=c400,
                code500cb=c500,
            )

        for stored in StoredFile.objects.filter(owner__in=list(users.values())):
            filestore_services.delete_stored_file(stored)
        for author, filename, content, hours_ago, auto_delete, ips in FILES:
            upload = SimpleUploadedFile(filename, content, content_type='text/plain')
            stored = filestore_services.save_upload(users[author], upload)
            link = filestore_services.create_share_link(stored)
            created = now - timedelta(hours=hours_ago)
            expires = created + timedelta(hours=settings.FILESHARE_TTL_HOURS) if auto_delete else None
            StoredFile.objects.filter(pk=stored.pk).update(
                created_at=created, auto_delete=auto_delete, expires_at=expires,
            )
            for index, ip in enumerate(ips):
                hit = DownloadLog.objects.create(
                    share_link=link, ip=ip, user_agent='Mozilla/5.0 (demo seed)',
                )
                DownloadLog.objects.filter(pk=hit.pk).update(
                    downloaded_at=created + timedelta(minutes=7 * (index + 1)),
                )
            StoredFile.objects.filter(pk=stored.pk).update(downloads_count=len(ips))

        # Runtime log files read by webchecker() and profile_page(); both are gitignored.
        (base_dir / 'cronlog.txt').write_text('\n'.join(CRON_LOG_LINES) + '\n', encoding='utf-8')
        (base_dir / 'locationsrobot.txt').write_text('\n'.join(ROBOT_LOG_LINES) + '\n', encoding='utf-8')

        self.stdout.write(self.style.SUCCESS(
            'Seeded %d users, %d links, %d clicks, %d web-check records.'
            % (len(users), len(entries), leads_total, len(WEBRECORDS))
        ))
        self.stdout.write('  admin / %s  (superuser, gear menu + Django admin)' % DEMO_PASSWORD)
        self.stdout.write('  casey / %s  (Customer)' % DEMO_PASSWORD)
        self.stdout.write('  demo  / %s  (regular user)' % DEMO_PASSWORD)
