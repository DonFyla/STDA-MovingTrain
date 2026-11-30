import logging
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.urls import reverse
from django.conf import settings
from django.utils import timezone
from django_ratelimit.decorators import ratelimit
from .location import checkout_country
from .models import PointTransaction
from .points_service import complete_pending_transaction, get_balance, matches_points_payment
from .flutterwave_service import initialize_transaction, verify_transaction, generate_reference
from .emails import send_points_purchased
from scheduling.emails import (
    send_recurring_booking_confirmed,
    send_special_booking_confirmed,
)


logger = logging.getLogger(__name__)


POINT_PACKAGES = [
    {"points": 1, "price": 10000, "label": "Single Class"},
    {"points": 4, "price": 38000, "label": "4 Classes", "savings": "5%"},
    {"points": 8, "price": 72000, "label": "8 Classes", "savings": "10%", "popular": True},
    {"points": 12, "price": 102000, "label": "12 Classes", "savings": "15%"},
    {"points": 20, "price": 160000, "label": "20 Classes", "savings": "20%"},
]

BANK_DETAILS = {
    "bank_name": "GT Bank",
    "account_number": "0878016456",
    "account_name": "The Moving Train Educational Services Ltd",
}

WHATSAPP_LINK = "https://wa.link/uj48gk"
PRICE_PER_POINT = 10000


def payments_index(request):
    return render(request, "payments/index.html")


@login_required
@ratelimit(key="ip", rate="5/m", method="POST", block=True)
def buy_points_view(request):
    kes_available = settings.POINT_PRICE_KES > 0
    supported_currencies = ("NGN", "KES") if kes_available else ("NGN",)
    if request.method == "POST":
        currency = request.POST.get("currency", "NGN")
    else:
        requested_currency = request.GET.get("currency")
        currency = request.session.get("points_checkout_currency")
        if requested_currency in supported_currencies:
            currency = requested_currency
            request.session["points_checkout_currency"] = currency
        elif currency not in supported_currencies:
            currency = "KES" if kes_available and checkout_country(request) == "KE" else "NGN"

    currency_valid = currency in supported_currencies
    if not currency_valid:
        currency = "NGN"
    price_per_point = settings.POINT_PRICE_KES if currency == "KES" else PRICE_PER_POINT
    point_packages = POINT_PACKAGES
    if currency == "KES":
        point_packages = [
            {
                **package,
                "price": (package["price"] * price_per_point + PRICE_PER_POINT // 2)
                // PRICE_PER_POINT,
            }
            for package in POINT_PACKAGES
        ]
    balance = get_balance(request.user)
    selected_package = None
    payment_reference = None
    authorization_url = None
    flutterwave_public_key = settings.FLUTTERWAVE_PUBLIC_KEY
    flutterwave_error = None

    if request.method == "POST" and not currency_valid:
        flutterwave_error = "Selected checkout currency is unavailable."
    elif request.method == "POST":
        action = request.POST.get("action")

        if action == "buy_package":
            try:
                points = int(request.POST.get("points", 0))
                price = int(request.POST.get("price", 0))
            except (TypeError, ValueError):
                flutterwave_error = "Invalid package selection."
                points = 0
                price = 0
            selected_package = next((p for p in point_packages if p["points"] == points), None)
            if not selected_package or selected_package["price"] != price:
                flutterwave_error = "Selected package is not valid."
                selected_package = None

        elif action == "buy_custom":
            try:
                points = int(request.POST.get("custom_amount", 0))
            except (TypeError, ValueError):
                points = 0
            if not 1 <= points <= min(2_147_483_647, (2**63 - 1) // price_per_point):
                flutterwave_error = "Please enter a valid amount."
            else:
                price = points * price_per_point
                selected_package = {"points": points, "price": price, "label": "Custom"}

        if selected_package and not flutterwave_error:
            payment_reference = generate_reference()
            redirect_url = request.build_absolute_uri(reverse("payments:flutterwave_callback"))

            # Create pending transaction first
            PointTransaction.objects.create(
                user=request.user,
                type="purchase",
                amount=selected_package["points"],
                balance_after=balance,
                payment_reference=payment_reference,
                payment_currency=currency,
                payment_amount=selected_package["price"],
                description=f"Purchase of {selected_package['points']} points - {selected_package['label']}",
                status="pending",
            )

            logger.info(
                "Initializing Flutterwave for user %s, ref %s, amount %s %s, key configured=%s",
                request.user.email,
                payment_reference,
                selected_package["price"],
                currency,
                bool(settings.FLUTTERWAVE_SECRET_KEY),
            )

            result = initialize_transaction(
                email=request.user.email,
                amount=selected_package["price"],
                reference=payment_reference,
                redirect_url=redirect_url,
                currency=currency,
                payment_options="card,mpesa" if currency == "KES" else None,
                metadata={
                    "points": selected_package["points"],
                    "price": selected_package["price"],
                    "label": selected_package["label"],
                    "user_id": str(request.user.id),
                },
            )

            if result["success"]:
                authorization_url = result["authorization_url"]
            else:
                flutterwave_error = f"Could not start payment: {result['message']}"
                logger.error("Flutterwave initialize failed for user %s: %s", request.user.email, result.get("message"))
                # Clean up the failed pending transaction
                PointTransaction.objects.filter(
                    payment_reference=payment_reference, status="pending"
                ).delete()

    context = {
        "point_packages": point_packages,
        "price_per_point": price_per_point,
        "currency": currency,
        "currency_prefix": "KES " if currency == "KES" else "₦",
        "kes_available": kes_available,
        "bank_details": BANK_DETAILS,
        "whatsapp_link": WHATSAPP_LINK,
        "balance": balance,
        "selected_package": selected_package,
        "payment_reference": payment_reference,
        "authorization_url": authorization_url,
        "flutterwave_public_key": flutterwave_public_key,
        "flutterwave_error": flutterwave_error,
    }
    return render(request, "payments/buy_points.html", context)


@login_required
@ratelimit(key="ip", rate="10/m", method="GET", block=True)
def flutterwave_callback_view(request):
    """Handle Flutterwave redirect after payment."""
    reference = request.GET.get("reference") or request.GET.get("tx_ref")
    if not reference:
        messages.error(request, "No payment reference provided.")
        return redirect("payments:buy_points")

    result = verify_transaction(reference)

    if not result["success"]:
        messages.error(request, f"Payment verification failed: {result['message']}")
        return redirect("payments:buy_points")

    status = result["status"]

    try:
        tx = PointTransaction.objects.get(
            payment_reference=reference, user=request.user, type="purchase"
        )
    except PointTransaction.DoesNotExist:
        messages.error(request, "Payment record not found.")
        return redirect("payments:buy_points")

    if status == "successful":
        if not matches_points_payment(tx, result) or tx.status not in ("pending", "completed"):
            messages.error(request, "Payment could not be matched to your purchase. Please contact support.")
            return redirect("payments:buy_points")
        if tx.status == "pending" and complete_pending_transaction(tx) is not None:
            send_points_purchased(request.user, tx)
        if tx.status != "completed":
            messages.error(request, "Payment could not be credited. Please contact support.")
            return redirect("payments:buy_points")
        payment_amount = tx.payment_amount if tx.payment_amount is not None else result.get("amount")
        if payment_amount is None:
            package = next((p for p in POINT_PACKAGES if p["points"] == tx.amount), None)
            payment_amount = package["price"] if package else tx.amount * PRICE_PER_POINT
        request.session["points_purchase_conversion"] = {
            "transaction_pk": str(tx.id),
            "value": str(payment_amount),
            "currency": tx.payment_currency,
            "transaction_id": tx.payment_reference or str(tx.id),
            "item_id": f"points-{tx.id}",
            "item_name": f"{tx.amount} Coaching Points",
        }
        messages.success(
            request,
            f"Payment successful! {tx.amount} points have been added to your balance.",
        )
        return redirect("accounts:dashboard")
    elif status in ("cancelled", "abandoned"):
        messages.warning(request, "Payment was not completed. You can try again.")
        return redirect("payments:buy_points")
    else:
        messages.error(request, f"Payment was not successful. Status: {status}")
        return redirect("payments:buy_points")


@login_required
@ratelimit(key="ip", rate="10/m", method="GET", block=True)
def booking_callback_view(request):
    """Handle Flutterwave redirect after payment for a recurring class booking."""
    from scheduling.models import Booking

    reference = request.GET.get("reference") or request.GET.get("tx_ref")
    if not reference:
        messages.error(request, "No payment reference provided.")
        return redirect("accounts:dashboard")

    result = verify_transaction(reference)

    if not result["success"]:
        messages.error(request, f"Payment verification failed: {result['message']}")
        return redirect("accounts:dashboard")

    status = result["status"]

    try:
        booking = Booking.objects.get(payment_reference=reference)
    except Booking.DoesNotExist:
        messages.error(request, "Booking record not found.")
        return redirect("accounts:dashboard")

    if status == "successful":
        expected_amount = Decimal(str(booking.monthly_amount))
        actual_amount = Decimal(str(result.get("amount") or result.get("data", {}).get("amount") or 0))
        if actual_amount != expected_amount:
            logger.warning(
                "Amount mismatch for booking %s: expected %s, got %s",
                booking.id,
                expected_amount,
                actual_amount,
            )
            messages.error(
                request,
                "Payment amount mismatch. Please contact support."
            )
            return redirect("accounts:dashboard")

        if booking.payment_status != "paid":
            booking.payment_status = "paid"
            booking.payment_date = timezone.now()
            booking.status = "confirmed"
            booking.subscription_status = "active"
            booking.next_billing_date = timezone.now() + timedelta(days=30)
            tx_data = result.get("data", {})
            if tx_data.get("subscription_id"):
                booking.flutterwave_subscription_id = str(tx_data["subscription_id"])
            booking.save(
                update_fields=[
                    "payment_status",
                    "payment_date",
                    "status",
                    "subscription_status",
                    "next_billing_date",
                    "flutterwave_subscription_id",
                ]
            )
            send_recurring_booking_confirmed(booking)
        messages.success(
            request,
            f"Payment successful! Your recurring booking with {booking.coach.name} is confirmed.",
        )
        return redirect("scheduling:booking_confirmation", booking_id=booking.id)
    elif status in ("cancelled", "abandoned"):
        messages.warning(request, "Payment was not completed. You can retry from your dashboard.")
        return redirect("accounts:dashboard")
    else:
        messages.error(request, f"Payment was not successful. Status: {status}")
        return redirect("accounts:dashboard")


@login_required
@ratelimit(key="ip", rate="10/m", method="GET", block=True)
def special_booking_callback_view(request):
    """Handle Flutterwave redirect after payment for a special coaching booking."""
    from scheduling.models import SpecialBooking

    reference = request.GET.get("reference") or request.GET.get("tx_ref")
    if not reference:
        messages.error(request, "No payment reference provided.")
        return redirect("accounts:dashboard")

    result = verify_transaction(reference)

    if not result["success"]:
        messages.error(request, f"Payment verification failed: {result['message']}")
        return redirect("accounts:dashboard")

    status = result["status"]

    try:
        booking = SpecialBooking.objects.get(payment_reference=reference)
    except SpecialBooking.DoesNotExist:
        messages.error(request, "Special booking record not found.")
        return redirect("accounts:dashboard")

    if status == "successful":
        expected_amount = Decimal(str(booking.total_amount))
        actual_amount = Decimal(str(result.get("amount") or result.get("data", {}).get("amount") or 0))
        if actual_amount != expected_amount:
            logger.warning(
                "Amount mismatch for special booking %s: expected %s, got %s",
                booking.id,
                expected_amount,
                actual_amount,
            )
            messages.error(
                request,
                "Payment amount mismatch. Please contact support."
            )
            return redirect("accounts:dashboard")

        if booking.payment_status != "paid":
            booking.payment_status = "paid"
            booking.payment_date = timezone.now()
            booking.status = "confirmed"
            booking.save(update_fields=["payment_status", "payment_date", "status"])
            send_special_booking_confirmed(booking)
        messages.success(
            request,
            f"Payment successful! Your special coaching with {booking.coach.name} is confirmed.",
        )
        return redirect("scheduling:special_booking_confirmation", booking_id=booking.id)
    elif status in ("cancelled", "abandoned"):
        messages.warning(request, "Payment was not completed. You can retry from your dashboard.")
        return redirect("accounts:dashboard")
    else:
        messages.error(request, f"Payment was not successful. Status: {status}")
        return redirect("accounts:dashboard")
