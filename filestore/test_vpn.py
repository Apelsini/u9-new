import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from . import vpn_relay, vpn_services
from .models import VpnAccount


@override_settings(VPN_MAX_ACCOUNTS=20)
class VpnAccessTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user('cust', 'c@x.by', 'pw12345!x', is_staff=True)
        self.plain = User.objects.create_user('plain', 'p@x.by', 'pw12345!x')

    def test_every_user_gets_slot_equal_to_id(self):
        for user in (self.customer, self.plain):
            self.assertEqual(VpnAccount.objects.get(user=user).slot, user.id)

    def test_sync_fills_pool(self):
        stats = vpn_services.sync_accounts()
        self.assertEqual(VpnAccount.objects.count(), 20)
        self.assertEqual(stats['reserved'], 2)
        self.assertEqual(stats['active'], 1)

    def test_only_customers_are_in_server_config(self):
        keys = [(a.slot, a.key) for a in vpn_services.active_accounts()]
        config = vpn_services.server_config(keys)
        clients = config['inbounds'][0]['settings']['clients']
        ids = {c['id'] for c in clients}
        self.assertIn(str(VpnAccount.objects.get(user=self.customer).key), ids)
        self.assertNotIn(str(VpnAccount.objects.get(user=self.plain).key), ids)

    def test_non_customer_cannot_download(self):
        self.client.force_login(self.plain)
        self.assertEqual(self.client.get('/tools/vpn/').status_code, 403)
        self.assertEqual(self.client.get('/tools/vpn/config/').status_code, 403)
        token = VpnAccount.objects.get(user=self.plain).feed_token
        self.assertEqual(self.client.get(f'/tools/vpn/feed/{token}/').status_code, 404)

    def test_customer_downloads_config(self):
        self.client.force_login(self.customer)
        response = self.client.get('/tools/vpn/config/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        account = VpnAccount.objects.get(user=self.customer)
        self.assertIn(str(account.key).encode(), response.content)

    def test_anonymous_redirected(self):
        self.assertEqual(self.client.get('/tools/vpn/').status_code, 302)


@override_settings(VPN_RELAY_MAX_STREAMS=1, VPN_RELAY_MAX_UPLOADS=1, VPN_LOCAL_PORT=1)
class VpnRelayCapTests(TestCase):
    """The relay must never take more app processes than its slots allow."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patches = [
            mock.patch.object(vpn_services, 'runtime_dir', return_value=Path(self.tmp.name)),
            mock.patch.object(vpn_services, 'worker_alive', return_value=True),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_stream_rejected_when_slot_busy(self):
        held = vpn_relay._acquire_slot('stream', 1)
        self.addCleanup(held.close)
        response = self.client.get('/vpn-tunnel/abc')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response['Retry-After'], '1')

    def test_upload_rejected_when_slot_busy(self):
        held = vpn_relay._acquire_slot('upload', 1)
        self.addCleanup(held.close)
        response = self.client.post('/vpn-tunnel/abc/0', data=b'x', content_type='application/octet-stream')
        self.assertEqual(response.status_code, 503)

    def test_free_slot_is_used_and_released(self):
        self.assertEqual(self.client.get('/vpn-tunnel/abc').status_code, 502)
        held = vpn_relay._acquire_slot('stream', 1)
        self.assertIsNotNone(held)
        held.close()

    @override_settings(VPN_RELAY_ENABLED=False)
    def test_disabled_relay_takes_no_slot(self):
        self.assertEqual(self.client.get('/vpn-tunnel/abc').status_code, 503)
        held = vpn_relay._acquire_slot('stream', 1)
        self.assertIsNotNone(held)
        held.close()
