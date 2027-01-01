import logging

from django.contrib.auth.models import User
from django.db import DatabaseError, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


@receiver(post_save, sender=User, dispatch_uid='u9_reserve_vpn_slot')
def reserve_vpn_slot(sender, instance, created, raw=False, **kwargs):
    if not created or raw:
        return
    from .vpn_services import reserve

    try:
        with transaction.atomic():
            reserve(instance)
    except (DatabaseError, ValueError) as error:
        logger.warning('Could not reserve VPN slot for user %s: %s', instance.pk, error)
