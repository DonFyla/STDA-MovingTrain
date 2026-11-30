import json
from datetime import date, time, timedelta
from unittest.mock import patch
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.html import escapejs
from scheduling.models import Booking
from .models import UserPoints, PointTransaction
from .points_service import add_points, use_points, get_balance
from .subscription_sync import sync_subscriptions

User = get_user_model()


def _mock_initialize_success(*args, **kwargs):
    return {
        "success": True,
        "authorization_url": "https://checkout.flutterwave.com/test-url",
        "reference": kwargs.get("reference", "FLT-TEST"),
        "message": "Transaction initialized",
    }


class BuyPointsViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="buyer@example.com",
            username="buyer",
            password="testpass123",
            full_name="Point Buyer",
        )

    def test_buy_points_page_requires_login(self):
        response = self.client.get(reverse("payments:buy_points"))
        self.assertEqual(response.status_code, 302)

    def test_buy_points_page_renders(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("payments:buy_points"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "payments/buy_points.html")
        self.assertContains(response, "Buy Points")

    @patch("payments.views.initialize_transaction", side_effect=_mock_initialize_success)
    def test_buy_points_package_creates_pending_transaction(self, mock_init):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("payments:buy_points"),
            {"action": "buy_package", "points": "8", "price": "72000"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pay with Flutterwave")
        self.assertContains(response, "https://checkout.flutterwave.com/test-url")
        self.assertEqual(PointTransaction.objects.count(), 1)
        tx = PointTransaction.objects.first()
        self.assertEqual(tx.type, "purchase")
        self.assertEqual(tx.amount, 8)
        self.assertEqual(tx.status, "pending")

    @patch("payments.views.initialize_transaction", side_effect=_mock_initialize_success)
    def test_buy_points_custom_amount_creates_pending_transaction(self, mock_init):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("payments:buy_points"),
            {"action": "buy_custom", "custom_amount": "5"},
        )
        self.assertEqual(response.status_code, 200)
        tx = PointTransaction.objects.first()
        self.assertEqual(tx.amount, 5)


@override_settings(POINT_PRICE_KES=1000)
class KenyaPointsCheckoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="buyer-ke@example.com", username="buyer-ke")
        self.client.force_login(self.user)
        self.buy_url = reverse("payments:buy_points")

    @override_settings(GEOIP_PATH="/configured/GeoLite2-Country.mmdb")
    @patch("payments.location._country_database")
    def test_kenyan_ip_suggests_kes_and_explicit_choice_overrides_it(self, database):
        from ipaddress import ip_address

        database.return_value.country_code.return_value = "KE"
        client_ip = {"HTTP_X_REAL_IP": "196.201.214.5", "REMOTE_ADDR": "172.18.0.2"}

        page = self.client.get(self.buy_url, **client_ip)
        self.assertEqual(page.context["currency"], "KES")
        self.assertContains(page, "M-Pesa")
        database.return_value.country_code.assert_called_once_with(ip_address("196.201.214.5"))

        page = self.client.get(self.buy_url, {"currency": "NGN"}, **client_ip)
        self.assertEqual(page.context["currency"], "NGN")
        page = self.client.get(self.buy_url, **client_ip)
        self.assertEqual(page.context["currency"], "NGN")
        database.assert_called_once()

    @override_settings(GEOIP_PATH="/configured/GeoLite2-Country.mmdb")
    @patch("payments.location._country_database")
    def test_unknown_or_unsupported_ip_country_defaults_to_ngn(self, database):
        from geoip2.errors import AddressNotFoundError

        for country in ("NG", "UG"):
            with self.subTest(country=country):
                database.return_value.country_code.return_value = country
                page = self.client.get(self.buy_url, REMOTE_ADDR="8.8.8.8")
                self.assertEqual(page.context["currency"], "NGN")

        database.return_value.country_code.side_effect = AddressNotFoundError("Unknown IP")
        page = self.client.get(self.buy_url, REMOTE_ADDR="8.8.8.8")
        self.assertEqual(page.context["currency"], "NGN")

    @override_settings(GEOIP_PATH="/configured/GeoLite2-Country.mmdb")
    @patch("payments.location._country_database", return_value=None)
    def test_unavailable_geolocation_preserves_ngn_default_and_kes_choice(self, database):
        page = self.client.get(self.buy_url, REMOTE_ADDR="8.8.8.8")
        self.assertEqual(page.context["currency"], "NGN")
        database.assert_called_once()

        page = self.client.get(self.buy_url, {"currency": "KES"}, REMOTE_ADDR="8.8.8.8")
        self.assertEqual(page.context["currency"], "KES")

    @override_settings(POINT_PRICE_KES=0)
    @patch("payments.views.checkout_country")
    def test_disabled_kes_skips_location_lookup(self, checkout_country):
        page = self.client.get(self.buy_url)
        self.assertEqual(page.context["currency"], "NGN")
        self.assertNotContains(page, "Kenya (KES)")
        checkout_country.assert_not_called()

    @patch("payments.views.checkout_country", return_value="KE")
    @patch("payments.views.initialize_transaction", side_effect=_mock_initialize_success)
    def test_location_does_not_change_submitted_currency(self, initialize, checkout_country):
        response = self.client.post(
            self.buy_url,
            {"action": "buy_package", "currency": "NGN", "points": "4", "price": "38000"},
        )
        self.assertContains(response, "Pay with Flutterwave")
        self.assertEqual(initialize.call_args.kwargs["currency"], "NGN")
        checkout_country.assert_not_called()

    @patch("payments.flutterwave_service.requests.post")
    def test_kenya_package_uses_hosted_kes_checkout(self, post):
        post.return_value.json.return_value = {
            "status": "success",
            "data": {"link": "https://checkout.flutterwave.com/test-url"},
        }

        page = self.client.get(self.buy_url, {"currency": "KES"})
        self.assertContains(page, "Kenya (KES)")
        self.assertContains(page, "M-Pesa")
        response = self.client.post(
            self.buy_url,
            {"action": "buy_package", "currency": "KES", "points": "4", "price": "3800"},
        )

        self.assertContains(response, "Pay with Flutterwave")
        tx = PointTransaction.objects.get()
        self.assertEqual((tx.amount, tx.payment_amount, tx.payment_currency), (4, 3800, "KES"))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["currency"], "KES")
        self.assertEqual(payload["amount"], 3800)
        self.assertEqual(payload["payment_options"], "card,mpesa")
        self.assertEqual(payload["tx_ref"], tx.payment_reference)

    @override_settings(POINT_PRICE_KES=0)
    @patch("payments.views.initialize_transaction")
    def test_disabled_kes_cannot_be_selected_in_a_post(self, initialize):
        response = self.client.post(
            self.buy_url,
            {"action": "buy_custom", "currency": "KES", "custom_amount": "4"},
        )
        self.assertContains(response, "Selected checkout currency is unavailable.")
        self.assertFalse(PointTransaction.objects.exists())
        initialize.assert_not_called()

    @override_settings(GOOGLE_ANALYTICS_ID="G-123456789")
    @patch("payments.views.verify_transaction")
    @patch("payments.webhook_views.verify_transaction")
    def test_checkout_requires_matching_charge_and_credits_once(self, webhook_verify, callback_verify):
        tx = PointTransaction.objects.create(
            user=self.user,
            type="purchase",
            amount=4,
            balance_after=0,
            payment_reference="FLT-KES-123",
            payment_amount=3800,
            payment_currency="KES",
            status="pending",
        )
        charge = {
            "success": True,
            "status": "successful",
            "reference": tx.payment_reference,
            "currency": "KES",
            "amount": 3800,
        }
        callback_url = reverse("payments:flutterwave_callback")
        callback_params = {"tx_ref": tx.payment_reference}
        webhook_url = reverse("payments:flutterwave_webhook")
        payload = {
            "event": "charge.completed",
            "data": {"tx_ref": tx.payment_reference, "status": "successful"},
        }
        from django.conf import settings

        callback_verify.return_value = {**charge, "currency": "NGN"}
        self.assertRedirects(self.client.get(callback_url, callback_params), self.buy_url)
        webhook_verify.return_value = {**charge, "amount": 3799}
        response = self.client.post(
            webhook_url, payload, content_type="application/json",
            HTTP_VERIF_HASH=settings.FLUTTERWAVE_WEBHOOK_SECRET,
        )
        self.assertEqual(response.status_code, 502)
        self.assertEqual(get_balance(self.user), 0)

        webhook_verify.return_value = charge
        response = self.client.post(
            webhook_url, payload, content_type="application/json",
            HTTP_VERIF_HASH=settings.FLUTTERWAVE_WEBHOOK_SECRET,
        )
        self.assertEqual(response.status_code, 200)
        callback_verify.return_value = charge
        response = self.client.get(callback_url, callback_params, follow=True)
        self.assertContains(response, "'currency': 'KES'")
        self.assertEqual(get_balance(self.user), 4)
        tx.refresh_from_db()
        self.assertEqual(tx.status, "completed")


class FlutterwaveCallbackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="callback@example.com",
            username="callbackuser",
            password="testpass123",
        )
        self.tx = PointTransaction.objects.create(
            user=self.user,
            type="purchase",
            amount=4,
            balance_after=0,
            payment_reference="FLT-CALLBACK-123",
            description="Test purchase",
            status="pending",
        )

    @patch("payments.views.verify_transaction")
    def test_callback_credits_points_on_success(self, mock_verify):
        mock_verify.return_value = {
            "success": True,
            "status": "successful",
            "reference": "FLT-CALLBACK-123",
        }
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("payments:flutterwave_callback"),
            {"reference": "FLT-CALLBACK-123"},
        )
        self.assertEqual(response.status_code, 302)
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "completed")
        self.assertEqual(get_balance(self.user), 4)
        self.assertEqual(PointTransaction.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "Your Points Purchase is Confirmed")

    @override_settings(
        GOOGLE_ANALYTICS_ID="G-123456789",
        GOOGLE_ADS_CONVERSION_ID="AW-123456789",
        GOOGLE_ADS_CONVERSION_LABEL="purchase_label",
    )
    @patch("payments.views.verify_transaction")
    def test_callback_tracks_points_purchase_once_on_dashboard(self, mock_verify):
        mock_verify.return_value = {
            "success": True,
            "status": "successful",
            "reference": "FLT-CALLBACK-123",
            "amount": 38000,
        }
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("payments:flutterwave_callback"),
            {"reference": "FLT-CALLBACK-123"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "accounts/dashboard_student.html")
        self.assertContains(response, f"'send_to': '{escapejs('AW-123456789')}/purchase_label'")
        self.assertContains(response, "'value': 38000.00")
        self.assertContains(response, "'currency': 'NGN'")
        self.assertContains(response, f"'transaction_id': '{escapejs('FLT-CALLBACK-123')}'")
        self.assertContains(response, "gtag('event', 'purchase'")
        self.assertContains(response, f"'send_to': '{escapejs('G-123456789')}'")
        self.assertContains(response, f"'item_id': '{escapejs(f'points-{self.tx.id}')}'")
        self.assertContains(response, "'item_name': '4 Coaching Points'")
        self.assertContains(response, "'price': 38000.00")
        self.assertContains(response, "'quantity': 1")
        self.tx.refresh_from_db()
        self.assertIsNotNone(self.tx.analytics_tracked_at)

        response = self.client.get(reverse("accounts:dashboard"))
        self.assertNotContains(response, "gtag('event', 'conversion'")
        self.assertNotContains(response, "gtag('event', 'purchase'")

    @override_settings(
        GOOGLE_ANALYTICS_ID="",
        GOOGLE_ADS_CONVERSION_ID="",
        GOOGLE_ADS_CONVERSION_LABEL="",
    )
    @patch("payments.views.verify_transaction")
    def test_points_purchase_does_not_track_without_ads_configuration(self, mock_verify):
        mock_verify.return_value = {
            "success": True,
            "status": "successful",
            "reference": "FLT-CALLBACK-123",
            "amount": 38000,
        }
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("payments:flutterwave_callback"),
            {"reference": "FLT-CALLBACK-123"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "gtag('event', 'conversion'")
        self.assertNotContains(response, "gtag('event', 'purchase'")
        self.tx.refresh_from_db()
        self.assertIsNone(self.tx.analytics_tracked_at)

    @patch("payments.views.verify_transaction")
    def test_callback_shows_error_on_failure(self, mock_verify):
        mock_verify.return_value = {
            "success": True,
            "status": "failed",
            "reference": "FLT-CALLBACK-123",
        }
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("payments:flutterwave_callback"),
            {"reference": "FLT-CALLBACK-123"},
        )
        self.assertEqual(response.status_code, 302)
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "pending")


class FlutterwaveWebhookTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="webhook@example.com",
            username="webhookuser",
            password="testpass123",
        )
        self.tx = PointTransaction.objects.create(
            user=self.user,
            type="purchase",
            amount=6,
            balance_after=0,
            payment_reference="FLT-WEBHOOK-123",
            description="Test purchase",
            status="pending",
        )

    def _signature(self, payload_bytes):
        # Flutterwave sends the dashboard's secret hash verbatim in the
        # verif-hash header — it is not an HMAC of the request body.
        from django.conf import settings

        return settings.FLUTTERWAVE_WEBHOOK_SECRET

    def test_webhook_credits_points_on_charge_completed(self):
        payload = {
            "event": "charge.completed",
            "data": {
                "tx_ref": "FLT-WEBHOOK-123",
                "status": "successful",
            },
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH=self._signature(body),
        )
        self.assertEqual(response.status_code, 200)
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "completed")
        self.assertEqual(get_balance(self.user), 6)
        self.assertEqual(PointTransaction.objects.count(), 1)

    def test_webhook_rejects_invalid_signature(self):
        payload = {
            "event": "charge.completed",
            "data": {"tx_ref": "FLT-WEBHOOK-123", "status": "successful"},
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH="invalid-signature",
        )
        self.assertEqual(response.status_code, 403)

    @patch("payments.webhook_views.verify_transaction")
    def test_webhook_confirms_booking_on_charge_completed(self, mock_verify):
        from scheduling.models import Booking, Coach

        coach = Coach.objects.create(name="Webhook Coach", email="webhookcoach@example.com")
        booking = Booking.objects.create(
            coach=coach,
            student_name="Webhook Student",
            student_email="webhookstudent@example.com",
            booking_date=date(2030, 12, 25),
            start_time=time(11, 0),
            end_time=time(12, 0),
            recurring_days=[1],
            recurring_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            sessions_per_month=4,
            monthly_amount=40000,
            payment_reference="BK-WEBHOOK-123",
            payment_status="pending",
            status="pending",
        )
        mock_verify.return_value = {
            "success": True,
            "data": {
                "status": "successful",
                "amount": 40000,  # 40000 NGN
                "tx_ref": "BK-WEBHOOK-123",
            },
        }

        payload = {
            "event": "charge.completed",
            "data": {"tx_ref": "BK-WEBHOOK-123", "status": "successful"},
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH=self._signature(body),
        )
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, "confirmed")
        self.assertEqual(booking.payment_status, "paid")
        self.assertIsNotNone(booking.payment_date)

    @patch("payments.webhook_views.verify_transaction")
    def test_webhook_confirms_special_booking_on_charge_completed(self, mock_verify):
        from scheduling.models import SpecialBooking, Coach

        coach = Coach.objects.create(name="Special Webhook Coach", email="specialwebhookcoach@example.com")
        booking = SpecialBooking.objects.create(
            coach=coach,
            student_name="Webhook Student",
            student_email="webhookstudent@example.com",
            total_sessions=2,
            session_dates=[
                {"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"},
                {"date": "2030-12-26", "start_time": "11:00", "end_time": "12:00"},
            ],
            hourly_rate=15000,
            total_amount=30000,
            payment_reference="SP-WEBHOOK-123",
            payment_status="pending",
            status="pending_payment",
        )
        mock_verify.return_value = {
            "success": True,
            "data": {
                "status": "successful",
                "amount": 30000,  # 30000 NGN
                "tx_ref": "SP-WEBHOOK-123",
            },
        }

        payload = {
            "event": "charge.completed",
            "data": {"tx_ref": "SP-WEBHOOK-123", "status": "successful"},
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH=self._signature(body),
        )
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, "confirmed")
        self.assertEqual(booking.payment_status, "paid")
        self.assertIsNotNone(booking.payment_date)

    @patch("payments.webhook_views.verify_transaction")
    def test_webhook_renews_subscription_on_charge_completed(self, mock_verify):
        from scheduling.models import Booking, Coach

        coach = Coach.objects.create(name="Subscription Coach", email="subcoach@example.com")
        booking = Booking.objects.create(
            coach=coach,
            student_name="Subscription Student",
            student_email="substudent@example.com",
            booking_date=date(2030, 12, 25),
            start_time=time(11, 0),
            end_time=time(12, 0),
            recurring_days=[1],
            recurring_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            sessions_per_month=4,
            monthly_amount=40000,
            payment_reference="BK-SUB-INITIAL",
            flutterwave_payment_plan_id="3807",
            payment_status="paid",
            status="confirmed",
            subscription_status="active",
        )
        mock_verify.return_value = {
            "success": True,
            "data": {
                "status": "successful",
                "amount": 40000,
                "tx_ref": "BK-SUB-RENEWAL-123",
                "subscription_id": "sub_999",
            },
        }

        payload = {
            "event": "charge.completed",
            "data": {
                "tx_ref": "BK-SUB-RENEWAL-123",
                "status": "successful",
                "plan_id": "3807",
            },
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH=self._signature(body),
        )
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.subscription_status, "active")
        self.assertEqual(booking.flutterwave_subscription_id, "sub_999")
        self.assertIsNotNone(booking.payment_date)
        self.assertIsNotNone(booking.next_billing_date)

    def test_webhook_rejects_when_secret_unconfigured(self):
        from django.test import override_settings

        with override_settings(FLUTTERWAVE_WEBHOOK_SECRET=""):
            payload = {
                "event": "charge.completed",
                "data": {"tx_ref": "FLT-WEBHOOK-123", "status": "successful"},
            }
            body = json.dumps(payload).encode("utf-8")
            response = self.client.post(
                reverse("payments:flutterwave_webhook"),
                data=body,
                content_type="application/json",
                HTTP_VERIF_HASH="anything",
            )
        self.assertEqual(response.status_code, 403)

    @patch("payments.webhook_views.verify_transaction")
    def test_webhook_renewal_with_duplicate_plan_bookings_updates_most_recent(
        self, mock_verify
    ):
        """Two active bookings sharing a plan must not 500 the webhook;
        the most recently paid one is treated as the renewee."""
        from scheduling.models import Booking, Coach

        coach = Coach.objects.create(name="Dup Coach", email="dupcoach@example.com")
        older = Booking.objects.create(
            coach=coach,
            student_name="Older Student",
            student_email="older@example.com",
            booking_date=date(2030, 12, 25),
            start_time=time(11, 0),
            end_time=time(12, 0),
            recurring_days=[1],
            recurring_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            sessions_per_month=4,
            monthly_amount=40000,
            flutterwave_payment_plan_id="3807",
            payment_status="paid",
            payment_date=timezone.now() - timedelta(days=40),
            status="confirmed",
            subscription_status="active",
        )
        newer = Booking.objects.create(
            coach=coach,
            student_name="Newer Student",
            student_email="newer@example.com",
            booking_date=date(2030, 12, 25),
            start_time=time(11, 0),
            end_time=time(12, 0),
            recurring_days=[1],
            recurring_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            sessions_per_month=4,
            monthly_amount=40000,
            flutterwave_payment_plan_id="3807",
            payment_status="paid",
            payment_date=timezone.now() - timedelta(days=2),
            status="confirmed",
            subscription_status="active",
        )
        mock_verify.return_value = {
            "success": True,
            "data": {
                "status": "successful",
                "amount": 40000,
                "tx_ref": "BK-SUB-RENEWAL-DUP",
                "subscription_id": "sub_dup",
            },
        }

        payload = {
            "event": "charge.completed",
            "data": {
                "tx_ref": "BK-SUB-RENEWAL-DUP",
                "status": "successful",
                "plan_id": "3807",
            },
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH=self._signature(body),
        )
        self.assertEqual(response.status_code, 200)
        newer.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual(newer.flutterwave_subscription_id, "sub_dup")
        self.assertNotEqual(older.flutterwave_subscription_id, "sub_dup")

    def test_webhook_cancels_subscription_on_subscription_cancelled(self):
        from scheduling.models import Booking, Coach

        coach = Coach.objects.create(name="Cancel Coach", email="cancelcoach@example.com")
        booking = Booking.objects.create(
            coach=coach,
            student_name="Cancel Student",
            student_email="cancelstudent@example.com",
            booking_date=date(2030, 12, 25),
            start_time=time(11, 0),
            end_time=time(12, 0),
            recurring_days=[1],
            recurring_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            sessions_per_month=4,
            monthly_amount=40000,
            flutterwave_payment_plan_id="3807",
            flutterwave_subscription_id="sub_123",
            payment_status="paid",
            status="confirmed",
            subscription_status="active",
        )

        payload = {
            "event": "subscription.cancelled",
            "data": {
                "status": "deactivated",
                "plan": {
                    "id": 3807,
                    "status": "cancel",
                },
            },
        }
        body = json.dumps(payload).encode("utf-8")
        response = self.client.post(
            reverse("payments:flutterwave_webhook"),
            data=body,
            content_type="application/json",
            HTTP_VERIF_HASH=self._signature(body),
        )
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.subscription_status, "cancelled")
        self.assertEqual(booking.status, "confirmed")


class SpecialBookingPaymentCallbackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="specialcallback@example.com",
            username="specialcallbackuser",
            password="testpass123",
        )
        from scheduling.models import SpecialBooking, Coach
        self.coach = Coach.objects.create(name="Special Coach", email="specialcoach@example.com")
        self.booking = SpecialBooking.objects.create(
            coach=self.coach,
            student=self.user,
            student_name="Special Student",
            student_email="specialcallback@example.com",
            total_sessions=1,
            session_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            hourly_rate=15000,
            total_amount=15000,
            payment_reference="SP-CALLBACK-123",
            payment_status="pending",
            status="pending_payment",
        )

    @patch("payments.views.verify_transaction")
    def test_special_booking_callback_confirms_on_success(self, mock_verify):
        mock_verify.return_value = {
            "success": True,
            "status": "successful",
            "reference": "SP-CALLBACK-123",
            "amount": 15000,
        }
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("payments:special_booking_callback"),
            {"reference": "SP-CALLBACK-123"},
        )
        self.assertEqual(response.status_code, 302)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(self.booking.payment_status, "paid")
        self.assertIsNotNone(self.booking.payment_date)
        self.assertEqual(len(mail.outbox), 2)
        subjects = [m.subject for m in mail.outbox]
        self.assertIn("Payment Received! Your Special Coaching is Confirmed", subjects)
        self.assertIn(f"Special Booking Confirmed - {self.booking.student_name}", subjects)
        coach_message = next(
            message for message in mail.outbox if message.to == [self.coach.email]
        )
        coach_html = coach_message.alternatives[0][0]
        self.assertNotIn("Hourly Rate:", coach_html)
        self.assertNotIn("Amount Paid:", coach_html)
        self.assertNotIn("Reference:", coach_html)
        self.assertNotIn("₦", coach_html)

    @patch("payments.views.verify_transaction")
    def test_special_booking_callback_shows_error_on_failure(self, mock_verify):
        mock_verify.return_value = {
            "success": True,
            "status": "failed",
            "reference": "SP-CALLBACK-123",
        }
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("payments:special_booking_callback"),
            {"reference": "SP-CALLBACK-123"},
        )
        self.assertEqual(response.status_code, 302)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "pending_payment")
        self.assertEqual(self.booking.payment_status, "pending")


class PointsServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="service@example.com",
            username="serviceuser",
            password="testpass123",
        )

    def test_add_points_increases_balance(self):
        add_points(self.user, 10, payment_reference="TEST-ADD")
        self.assertEqual(get_balance(self.user), 10)
        points = UserPoints.objects.get(user=self.user)
        self.assertEqual(points.total_purchased, 10)
        self.assertIsNotNone(points.expires_at)

    def test_use_points_decreases_balance(self):
        add_points(self.user, 10)
        use_points(self.user, 3, description="Used for booking")
        self.assertEqual(get_balance(self.user), 7)
        tx = PointTransaction.objects.filter(type="usage").first()
        self.assertEqual(tx.amount, -3)
        self.assertEqual(tx.balance_after, 7)

    def test_use_points_raises_when_insufficient(self):
        add_points(self.user, 2)
        with self.assertRaises(ValueError):
            use_points(self.user, 5)


class PointsAdminApproveTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="admin@example.com",
            username="adminuser",
            password="adminpass123",
        )
        self.student = User.objects.create_user(
            email="student@example.com",
            username="studentuser",
            password="testpass123",
        )
        self.tx = PointTransaction.objects.create(
            user=self.student,
            type="purchase",
            amount=8,
            balance_after=0,
            payment_reference="FLT-TEST-123",
            description="Test purchase",
            status="pending",
        )

    def test_admin_approve_purchase_credits_points(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            "/admin/payments/pointtransaction/",
            {
                "action": "approve_purchases",
                "_selected_action": [str(self.tx.id)],
            },
        )
        self.assertEqual(response.status_code, 302)

        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "completed")

        points = UserPoints.objects.get(user=self.student)
        self.assertEqual(points.balance, 8)
        self.assertEqual(points.total_purchased, 8)

    def test_admin_approve_skips_non_pending(self):
        self.tx.status = "completed"
        self.tx.save()
        self.client.force_login(self.admin_user)
        response = self.client.post(
            "/admin/payments/pointtransaction/",
            {
                "action": "approve_purchases",
                "_selected_action": [str(self.tx.id)],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(UserPoints.objects.filter(user=self.student).exists())


class PointsAdminPageTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="adminpage@example.com",
            username="adminpageuser",
            password="adminpass123",
        )
        self.student = User.objects.create_user(
            email="studentpage@example.com",
            username="studentpageuser",
            password="testpass123",
        )
        self.tx = PointTransaction.objects.create(
            user=self.student,
            type="purchase",
            amount=5,
            balance_after=0,
            payment_reference="FLT-PAGE-123",
            description="Test pending purchase",
            status="pending",
        )

    def test_points_admin_requires_superuser(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("payments:points_admin"))
        self.assertEqual(response.status_code, 302)

    def test_points_admin_renders_for_superuser(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(reverse("payments:points_admin"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "payments/points_admin.html")
        self.assertContains(response, "FLT-PAGE-123")

    def test_points_admin_approves_pending_transaction(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse("payments:points_admin"),
            {"action": "approve_pending", "tx_id": str(self.tx.id)},
        )
        self.assertEqual(response.status_code, 302)
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "completed")
        points = UserPoints.objects.get(user=self.student)
        self.assertEqual(points.balance, 5)

    def test_points_admin_rejects_pending_transaction(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse("payments:points_admin"),
            {"action": "reject_pending", "tx_id": str(self.tx.id)},
        )
        self.assertEqual(response.status_code, 302)
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "rejected")

    def test_points_admin_awards_points(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse("payments:points_admin"),
            {
                "action": "award_points",
                "user_id": str(self.student.id),
                "amount": "10",
                "reason": "Manual bonus",
                "reference": "BONUS-1",
            },
        )
        self.assertEqual(response.status_code, 302)
        points = UserPoints.objects.get(user=self.student)
        self.assertEqual(points.balance, 10)
        tx = PointTransaction.objects.filter(type="bonus", amount=10).first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.status, "completed")

    def test_points_admin_search_finds_user(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(
            reverse("payments:points_admin"),
            {"q": "studentpage@example.com"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "studentpage@example.com")


class FlutterwaveServiceTests(TestCase):
    @patch("payments.flutterwave_service.requests.post")
    @patch("payments.flutterwave_service.settings.FLUTTERWAVE_SECRET_KEY", "FLWSECK_TEST-123")
    def test_initialize_transaction_returns_url_on_success(self, mock_post):
        mock_post.return_value.json.return_value = {
            "status": "success",
            "message": "Authorization URL created",
            "data": {
                "link": "https://checkout.flutterwave.com/test",
                "tx_ref": "FLT-123",
            },
        }
        mock_post.return_value.raise_for_status = lambda: None

        from payments.flutterwave_service import initialize_transaction
        result = initialize_transaction("test@example.com", 1000, "FLT-123")
        self.assertTrue(result["success"])
        self.assertEqual(result["authorization_url"], "https://checkout.flutterwave.com/test")
        self.assertEqual(result["reference"], "FLT-123")

    @patch("payments.flutterwave_service.requests.post")
    @patch("payments.flutterwave_service.settings.FLUTTERWAVE_SECRET_KEY", "FLWSECK_TEST-123")
    def test_initialize_transaction_returns_error_on_failure(self, mock_post):
        from requests import HTTPError
        mock_response = mock_post.return_value
        mock_response.raise_for_status.side_effect = HTTPError("401 Unauthorized")
        mock_response.json.return_value = {"message": "Invalid key"}

        from payments.flutterwave_service import initialize_transaction
        result = initialize_transaction("test@example.com", 1000, "FLT-123")
        self.assertFalse(result["success"])
        self.assertIn("Invalid key", result["message"])

    @patch("payments.flutterwave_service.requests.get")
    @patch("payments.flutterwave_service.settings.FLUTTERWAVE_SECRET_KEY", "FLWSECK_TEST-123")
    def test_verify_transaction_returns_status_on_success(self, mock_get):
        mock_get.return_value.json.return_value = {
            "status": "success",
            "message": "Verification successful",
            "data": {
                "status": "successful",
                "amount": 1000,
                "tx_ref": "FLT-123",
                "customer": {"email": "test@example.com"},
            },
        }
        mock_get.return_value.raise_for_status = lambda: None

        from payments.flutterwave_service import verify_transaction
        result = verify_transaction("FLT-123")
        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "successful")


    @patch("payments.flutterwave_service.requests.put")
    @patch("payments.flutterwave_service.settings.FLUTTERWAVE_SECRET_KEY", "FLWSECK_TEST-123")
    def test_cancel_subscription_uses_put(self, mock_put):
        mock_put.return_value.json.return_value = {
            "status": "success",
            "message": "Subscription cancelled",
        }
        mock_put.return_value.raise_for_status = lambda: None

        from payments.flutterwave_service import cancel_subscription
        result = cancel_subscription("sub_123")

        self.assertTrue(result["success"])
        mock_put.assert_called_once()
        self.assertEqual(
            mock_put.call_args.args[0],
            "https://api.flutterwave.com/v3/subscriptions/sub_123/cancel",
        )

    @patch("payments.flutterwave_service.requests.put")
    @patch("payments.flutterwave_service.settings.FLUTTERWAVE_SECRET_KEY", "FLWSECK_TEST-123")
    def test_cancel_payment_plan_uses_put(self, mock_put):
        mock_put.return_value.json.return_value = {
            "status": "success",
            "message": "Payment plan cancelled",
        }
        mock_put.return_value.raise_for_status = lambda: None

        from payments.flutterwave_service import cancel_payment_plan
        result = cancel_payment_plan("3807")

        self.assertTrue(result["success"])
        mock_put.assert_called_once()
        self.assertEqual(
            mock_put.call_args.args[0],
            "https://api.flutterwave.com/v3/payment-plans/3807/cancel",
        )


class SubscriptionSyncTests(TestCase):
    """Daily reconciliation with Flutterwave's API: subscription status sync
    and backfill of renewals the webhook missed."""

    def setUp(self):
        from scheduling.models import Coach

        self.coach = Coach.objects.create(
            name="Sync Coach", email="synccoach@example.com"
        )
        self.booking = Booking.objects.create(
            coach=self.coach,
            student_name="Sync Student",
            student_email="syncstudent@example.com",
            booking_date=date(2030, 12, 25),
            start_time=time(11, 0),
            end_time=time(12, 0),
            recurring_days=[1],
            recurring_dates=[{"date": "2030-12-25", "start_time": "11:00", "end_time": "12:00"}],
            sessions_per_month=4,
            monthly_amount=40000,
            payment_reference="BK-SYNC-1",
            payment_status="paid",
            payment_date=timezone.now() - timedelta(days=40),
            status="confirmed",
            subscription_status="active",
            flutterwave_payment_plan_id="5500",
        )

    def _sync(self, subscriptions, transactions):
        with (
            patch(
                "payments.subscription_sync.list_all_subscriptions",
                return_value=(subscriptions, None),
            ),
            patch(
                "payments.subscription_sync.list_all_successful_transactions",
                return_value=(transactions, None),
            ),
        ):
            return sync_subscriptions()

    def test_cancelled_subscription_keeps_paid_booking_confirmed(self):
        result = self._sync(
            subscriptions=[
                {
                    "id": "sub_sync",
                    "plan": 5500,
                    "status": "cancelled",
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
            transactions=[],
        )
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.subscription_status, "cancelled")
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(result["status_synced"], 1)

    def test_active_subscription_updates_stale_next_billing_date(self):
        next_payment = (timezone.now() + timedelta(days=20)).date()
        result = self._sync(
            subscriptions=[
                {
                    "id": "sub_sync",
                    "plan": 5500,
                    "status": "active",
                    "next_payment_date": next_payment.isoformat(),
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
            transactions=[],
        )
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.flutterwave_subscription_id, "sub_sync")
        self.assertIsNotNone(self.booking.next_billing_date)
        self.assertEqual(
            self.booking.next_billing_date.date(), next_payment
        )
        self.assertEqual(result["status_synced"], 0)
        self.assertGreaterEqual(result["billing_synced"], 1)

    def test_missed_renewal_is_backfilled_and_receipt_sent(self):
        charged_at = timezone.now() - timedelta(days=10)
        result = self._sync(
            subscriptions=[
                {
                    "id": "sub_sync",
                    "plan": 5500,
                    "status": "active",
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
            transactions=[
                {
                    "tx_ref": "FW-RENEWAL-1",
                    "amount": 40000,
                    "created_at": charged_at.isoformat(),
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
        )
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.payment_date, charged_at)
        self.assertEqual(
            self.booking.next_billing_date, charged_at + timedelta(days=30)
        )
        self.assertEqual(result["backfilled"], 1)
        self.assertEqual(len(mail.outbox), 2)
        recipients = {message.to[0] for message in mail.outbox}
        self.assertEqual(recipients, {"syncstudent@example.com", "synccoach@example.com"})
        coach_message = next(message for message in mail.outbox if message.to == [self.coach.email])
        coach_html = coach_message.alternatives[0][0]
        self.assertEqual(coach_message.subject, "Recurring Classes Continue - Sync Student")
        self.assertIn("recurring classes will continue as scheduled", coach_html)
        self.assertIn("Recurring Schedule", coach_html)
        self.assertNotIn("₦", coach_html)
        self.assertNotIn("Next billing date", coach_html)
        self.assertNotIn(self.booking.payment_reference, coach_html)

    def test_first_payment_tx_is_not_treated_as_renewal(self):
        # The first payment's tx timestamp precedes the recorded payment_date
        # (set at confirmation), so the date guard excludes it.
        recorded = timezone.now() - timedelta(days=39)
        self.booking.payment_date = recorded
        self.booking.save()
        result = self._sync(
            subscriptions=[
                {
                    "id": "sub_sync",
                    "plan": 5500,
                    "status": "active",
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
            transactions=[
                {
                    "tx_ref": "BK-SYNC-1",
                    "amount": 40000,
                    "created_at": (timezone.now() - timedelta(days=40)).isoformat(),
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
        )
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.payment_date, recorded)
        self.assertEqual(result["backfilled"], 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_renewal_reusing_first_payment_tx_ref_is_backfilled(self):
        """Flutterwave renewals can reuse the original tx_ref; only the
        charge date distinguishes them from the first payment."""
        first_charge = timezone.now() - timedelta(days=40)
        self.booking.payment_date = first_charge + timedelta(seconds=22)
        self.booking.save()
        renewal_charge = timezone.now() - timedelta(days=10)
        result = self._sync(
            subscriptions=[
                {
                    "id": "sub_sync",
                    "plan": 5500,
                    "status": "active",
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
            transactions=[
                {
                    "tx_ref": "BK-SYNC-1",
                    "amount": 40000,
                    "created_at": first_charge.isoformat(),
                    "customer": {"email": "syncstudent@example.com"},
                },
                {
                    "tx_ref": "BK-SYNC-1",  # same reference, one month later
                    "amount": 40000,
                    "created_at": renewal_charge.isoformat(),
                    "customer": {"email": "syncstudent@example.com"},
                },
            ],
        )
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.payment_date, renewal_charge)
        self.assertEqual(
            self.booking.next_billing_date, renewal_charge + timedelta(days=30)
        )
        self.assertEqual(result["backfilled"], 1)
        self.assertEqual(len(mail.outbox), 2)

    def test_unchanged_state_is_noop(self):
        next_payment = timezone.now() + timedelta(days=20)
        self.booking.next_billing_date = next_payment
        self.booking.flutterwave_subscription_id = "sub_sync"
        self.booking.save()
        result = self._sync(
            subscriptions=[
                {
                    "id": "sub_sync",
                    "plan": 5500,
                    "status": "active",
                    "next_payment_date": next_payment.isoformat(),
                    "customer": {"email": "syncstudent@example.com"},
                }
            ],
            transactions=[],
        )
        self.assertEqual(
            result, {"status_synced": 0, "billing_synced": 0, "backfilled": 0}
        )
        self.assertEqual(len(mail.outbox), 0)
