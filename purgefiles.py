"""Delete expired file-share uploads. Cron: every hour.

Files past their 48-hour timer are also cleaned up lazily whenever the file
sharing page or a download link is opened; this script does it on a schedule
even when nobody visits.
"""
import os

os.chdir(os.path.dirname(os.path.abspath(__file__)))

for _thread_var in (
    'OPENBLAS_NUM_THREADS',
    'OMP_NUM_THREADS',
    'MKL_NUM_THREADS',
    'NUMEXPR_NUM_THREADS',
    'VECLIB_MAXIMUM_THREADS',
):
    os.environ.setdefault(_thread_var, '1')

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "urls.settings")

import django
django.setup()

from filestore.services import purge_expired_files


def run():
    removed = purge_expired_files()
    print(f'purgefiles: removed {removed} expired file(s)')


if __name__ == '__main__':
    run()
