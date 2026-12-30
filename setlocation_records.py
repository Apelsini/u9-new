"""Optional batched backfill for older click records without city/country data."""
import os
from datetime import datetime

os.chdir(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'urls.settings')

import django
django.setup()

from polls.geolocation import location_for_ip
from polls.models import Leads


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
    try:
        with open('locationsrobot.txt', 'a', encoding='utf-8') as log_file:
            log_file.write(message + '\n')
    except OSError:
        pass
    return updated


def run():
    process_notifications()


if __name__ == '__main__':
    run()
