from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from polls.geolocation import location_for_ip
from polls.models import IpLocationCache, Leads, Urlentry
from polls.snapshots import _valid_target


class GeoLocationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('link-owner', password='test')
        now = timezone.now()
        self.entry = Urlentry.objects.create(
            author=self.owner,
            url_text='https://example.com/article',
            url_id=1,
            url_short='AbC',
            snapshot='',
            qr_code='/qr/AbC.png',
            datetime_available_from=now,
            datetime_available_to=now,
            partner_ads='',
        )

    @patch('polls.geolocation.requests.get')
    def test_public_ip_result_is_cached_and_reused(self, get):
        response = Mock(status_code=200)
        response.json.return_value = {
            'success': True,
            'city': 'Paris',
            'country': 'France',
        }
        get.return_value = response

        first = location_for_ip('8.8.8.8')
        second = location_for_ip('8.8.8.8')

        self.assertEqual(first, {'city': 'Paris', 'country': 'France', 'location': 'Paris, France'})
        self.assertEqual(second, first)
        get.assert_called_once()
        self.assertEqual(IpLocationCache.objects.count(), 1)

    @patch('polls.geolocation.requests.get')
    def test_non_public_ip_is_never_sent_to_provider(self, get):
        self.assertEqual(location_for_ip('127.0.0.1')['location'], 'Unknown')
        get.assert_not_called()

    def test_short_link_click_stores_city_and_country_immediately(self):
        with patch('polls.views.location_for_ip', return_value={
            'city': 'Paris', 'country': 'France', 'location': 'Paris, France',
        }) as lookup:
            response = self.client.get(
                reverse('polls:short', args=[self.entry.url_short]),
                REMOTE_ADDR='8.8.8.8',
            )

        self.assertEqual(response.status_code, 200)
        lookup.assert_called_once_with('8.8.8.8')
        lead = Leads.objects.get(urlentry=self.entry)
        self.assertEqual((lead.city, lead.country, lead.location), ('Paris', 'France', 'Paris, France'))

    def test_statistics_are_infographics_with_city_and_country(self):
        Leads.objects.create(
            urlentry=self.entry,
            follower_info='example.com',
            follower_os_info='Mozilla/5.0 (Windows NT 10.0; Win64) Chrome/131.0',
            follower_fromwhere='8.8.8.8',
            location='Paris, France',
            city='Paris',
            country='France',
        )
        self.client.force_login(self.owner)
        response = self.client.get(reverse('polls:results', args=[self.entry.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Clicks by day')
        self.assertContains(response, 'Paris, France')
        self.assertNotContains(response, '<table')

    def test_qr_code_is_rendered_locally(self):
        response = self.client.get(reverse('polls:qr_code', args=[self.entry.url_short]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG\r\n\x1a\n'))

    def test_snapshot_renderer_blocks_private_and_non_web_destinations(self):
        self.assertIsNone(_valid_target('http://127.0.0.1/secret'))
        self.assertIsNone(_valid_target('http://192.168.1.1/'))
        self.assertIsNone(_valid_target('file:///etc/passwd'))
        self.assertIsNone(_valid_target('http://example.com:8080/'))
