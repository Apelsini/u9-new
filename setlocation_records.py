"""Optional batched backfill for older click records without city/country data."""
import os
from datetime import datetime

os.chdir(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'urls.settings')

import django
django.setup()

from polls.geolocation import location_for_ip
from polls.models import Leads

ROBOT_LOG_PATH = 'locationsrobot.txt'
ROBOT_LOG_MAX_LINES = 10


def process_notifications(batch_size=250):
    started_at = datetime.now()
    leads = list(
        Leads.objects.filter(city='', country='').order_by('follow_date')[:batch_size]
    )
    updated = 0
    for lead in leads:
        location = location_for_ip(lead.follower_fromwhere)
        lead.city = location['city']
        lead.country = location['country']
        lead.location = location['location']
        lead.save(update_fields=['city', 'country', 'location'])
        updated += 1
    message = f'{updated} click locations updated at {started_at:%Y-%m-%d %H:%M:%S}'
    print(message)
    append_robot_log(message)
    return updated


def append_robot_log(message, path=ROBOT_LOG_PATH, max_lines=ROBOT_LOG_MAX_LINES):
    """Append a line to the robot log, keeping only the newest ``max_lines`` entries."""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as log_file:
            lines = [line.rstrip('\n') for line in log_file if line.strip()]
    except FileNotFoundError:
        lines = []
    except OSError:
        return
    lines.append(message)
    lines = lines[-max_lines:]
    tmp_path = f'{path}.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8') as tmp_file:
            tmp_file.write('\n'.join(lines) + '\n')
        os.replace(tmp_path, path)
    except OSError:
        pass


def run():
    process_notifications()


if __name__ == '__main__':
    run()
