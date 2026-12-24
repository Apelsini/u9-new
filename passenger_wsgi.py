import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

# Shared cPanel hosting limits the number of processes/threads per account (LVE/RLIMIT_NPROC).
# OpenBLAS (used by numpy/pandas) and OpenMP default to one thread per CPU core and then fail
# with "pthread_create failed ... Resource temporarily unavailable". Keep them single-threaded.
for _thread_var in (
    'OPENBLAS_NUM_THREADS',
    'OMP_NUM_THREADS',
    'MKL_NUM_THREADS',
    'NUMEXPR_NUM_THREADS',
    'VECLIB_MAXIMUM_THREADS',
):
    os.environ.setdefault(_thread_var, '1')

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'urls.settings')
os.environ.setdefault('DEBUG', '0')

from urls.wsgi import application  # noqa: E402,F401
