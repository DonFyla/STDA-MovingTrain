import hmac
import requests
import secrets
import time
from django.conf import settings


FLUTTERWAVE_BASE_URL = "https://api.flutterwave.com/v3"


def _get_headers():
    secret_key = settings.FLUTTERWAVE_SECRET_KEY
    if not secret_key:
        raise RuntimeError("FLUTTERWAVE_SECRET_KEY is not set.")
    return {
        "Authorization": f"Bearer {secret_key}",
        "Content-Type": "application/json",
    }


def initialize_transaction(
    email,
    amount,
    reference,
    redirect_url=None,
    metadata=None,
    payment_plan=None,
    *,
    currency="NGN",
    payment_options=None,
):
    """
    Initialize a Flutterwave transaction.

    Args:
        email: customer email
        amount: amount in the selected currency’s base units
        reference: unique transaction reference (tx_ref)
        redirect_url: optional URL for Flutterwave to redirect to after payment
        metadata: optional dict attached to the transaction
        payment_plan: optional Flutterwave payment plan ID for subscriptions

    Returns:
        dict with success (bool), authorization_url, reference, message
    """
    url = f"{FLUTTERWAVE_BASE_URL}/payments"
    payload = {
        "tx_ref": reference,
        "amount": amount,
        "currency": currency,
        "redirect_url": redirect_url,
        "customer": {"email": email},
        "customizations": {
            "title": "Moving Train Chess Academy",
            "description": "Purchase points or book a coaching session",
            "logo": "https://www.themovingtrain.org/static/images/others/logo.svg",
        },
        "meta": metadata or {},
    }
    if payment_options:
        payload["payment_options"] = payment_options
    if payment_plan is not None:
        payload["payment_plan"] = payment_plan

    try:
        response = requests.post(url, headers=_get_headers(), json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()

        if data.get("status") == "success" and data.get("data"):
            return {
                "success": True,
                "authorization_url": data["data"]["link"],
                "reference": data["data"].get("tx_ref", reference),
                "message": data.get("message", "Transaction initialized"),
            }
        return {
            "success": False,
            "message": data.get("message", "Failed to initialize transaction"),
        }
    except RuntimeError as e:
        return {
            "success": False,
            "message": str(e),
        }
    except requests.HTTPError as e:
        try:
            error_body = response.json()
            message = error_body.get("message", str(e))
        except ValueError:
            message = str(e)
        return {
            "success": False,
            "message": f"Flutterwave error: {message}",
        }
    except requests.RequestException as e:
        return {
            "success": False,
            "message": f"Flutterwave request failed: {e}",
        }


def verify_transaction(reference):
    """
    Verify a Flutterwave transaction by reference (tx_ref).

    Returns:
        dict with success (bool), status, amount, email, reference, message, data
    """
    url = f"{FLUTTERWAVE_BASE_URL}/transactions/verify_by_reference"

    try:
        response = requests.get(
            url,
            headers=_get_headers(),
            params={"tx_ref": reference},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()

        if data.get("status") == "success" and data.get("data"):
            tx_data = data["data"]
            # Flutterwave amounts are returned in the original currency unit.
            amount = tx_data.get("amount")
            charged_amount = tx_data.get("charged_amount")
            return {
                "success": True,
                "status": tx_data.get("status"),  # e.g. "successful"
                "amount": amount,
                "currency": tx_data.get("currency"),
                "charged_amount": charged_amount,
                "email": tx_data.get("customer", {}).get("email"),
                "reference": tx_data.get("tx_ref"),
                "transaction_id": tx_data.get("id"),
                "message": data.get("message", "Verification successful"),
                "data": tx_data,
            }
        return {
            "success": False,
            "message": data.get("message", "Verification failed"),
        }
    except RuntimeError as e:
        return {
            "success": False,
            "message": str(e),
        }
    except requests.HTTPError as e:
        try:
            error_body = response.json()
            message = error_body.get("message", str(e))
        except ValueError:
            message = str(e)
        return {
            "success": False,
            "message": f"Flutterwave error: {message}",
        }
    except requests.RequestException as e:
        return {
            "success": False,
            "message": f"Flutterwave request failed: {e}",
        }


def generate_reference(prefix="FLT"):
    """Generate a unique payment reference."""
    return f"{prefix}-{int(time.time())}-{secrets.token_hex(4)}"


def _parse_response(response):
    """Return JSON body or a dict with an error message."""
    try:
        return response.json()
    except ValueError:
        return {"message": "Invalid response from Flutterwave"}


def list_subscriptions(page=1):
    """List subscriptions on the Flutterwave account (one page).

    Returns dict with success (bool), data (list), message.
    """
    url = f"{FLUTTERWAVE_BASE_URL}/subscriptions"
    try:
        response = requests.get(
            url, headers=_get_headers(), params={"page": page}, timeout=30
        )
        response.raise_for_status()
        data = _parse_response(response)
        if data.get("status") == "success":
            return {
                "success": True,
                "data": data.get("data") or [],
                "message": data.get("message", "OK"),
            }
        return {"success": False, "data": [], "message": data.get("message", "Failed")}
    except RuntimeError as e:
        return {"success": False, "data": [], "message": str(e)}
    except requests.RequestException as e:
        return {"success": False, "data": [], "message": f"Flutterwave request failed: {e}"}


def list_all_subscriptions(max_pages=50):
    """Fetch every subscription page. Returns (subscriptions, error)."""
    subscriptions = []
    for page in range(1, max_pages + 1):
        result = list_subscriptions(page)
        if not result["success"]:
            return subscriptions, result["message"]
        batch = result["data"]
        if not batch:
            break
        subscriptions.extend(batch)
        if len(batch) < 10:  # last page (default page size is 10)
            break
    return subscriptions, None


def list_successful_transactions(from_date, to_date, page=1):
    """List successful transactions in a date window (YYYY-MM-DD strings).

    Returns dict with success (bool), data (list), message.
    """
    url = f"{FLUTTERWAVE_BASE_URL}/transactions"
    params = {"page": page, "from": from_date, "to": to_date, "status": "successful"}
    try:
        response = requests.get(
            url, headers=_get_headers(), params=params, timeout=30
        )
        response.raise_for_status()
        data = _parse_response(response)
        if data.get("status") == "success":
            return {
                "success": True,
                "data": data.get("data") or [],
                "message": data.get("message", "OK"),
            }
        return {"success": False, "data": [], "message": data.get("message", "Failed")}
    except RuntimeError as e:
        return {"success": False, "data": [], "message": str(e)}
    except requests.RequestException as e:
        return {"success": False, "data": [], "message": f"Flutterwave request failed: {e}"}


def list_all_successful_transactions(from_date, to_date, max_pages=100):
    """Fetch every page of successful transactions in the window."""
    transactions = []
    for page in range(1, max_pages + 1):
        result = list_successful_transactions(from_date, to_date, page)
        if not result["success"]:
            return transactions, result["message"]
        batch = result["data"]
        if not batch:
            break
        transactions.extend(batch)
        if len(batch) < 10:
            break
    return transactions, None


def create_payment_plan(amount, name, interval="monthly", currency="NGN", duration=None):
    """
    Create a Flutterwave payment plan for subscriptions.

    Args:
        amount: amount to charge per interval
        name: plan name
        interval: billing interval (hourly, daily, weekly, monthly, etc.)
        currency: currency code
        duration: number of intervals to charge; None means indefinite

    Returns:
        dict with success (bool), plan_id, data, message
    """
    url = f"{FLUTTERWAVE_BASE_URL}/payment-plans"
    payload = {
        "amount": amount,
        "name": name,
        "interval": interval,
        "currency": currency,
    }
    if duration is not None:
        payload["duration"] = duration

    try:
        response = requests.post(url, headers=_get_headers(), json=payload, timeout=30)
        response.raise_for_status()
        data = _parse_response(response)

        if data.get("status") == "success" and data.get("data"):
            plan_data = data["data"]
            return {
                "success": True,
                "plan_id": plan_data.get("id"),
                "data": plan_data,
                "message": data.get("message", "Payment plan created"),
            }
        return {
            "success": False,
            "message": data.get("message", "Failed to create payment plan"),
        }
    except RuntimeError as e:
        return {"success": False, "message": str(e)}
    except requests.HTTPError as e:
        data = _parse_response(response)
        return {
            "success": False,
            "message": f"Flutterwave error: {data.get('message', str(e))}",
        }
    except requests.RequestException as e:
        return {"success": False, "message": f"Flutterwave request failed: {e}"}


def cancel_payment_plan(plan_id):
    """Cancel a Flutterwave payment plan and all its subscriptions."""
    url = f"{FLUTTERWAVE_BASE_URL}/payment-plans/{plan_id}/cancel"

    try:
        response = requests.put(url, headers=_get_headers(), timeout=30)
        response.raise_for_status()
        data = _parse_response(response)

        if data.get("status") == "success":
            return {
                "success": True,
                "message": data.get("message", "Payment plan cancelled"),
            }
        return {
            "success": False,
            "message": data.get("message", "Failed to cancel payment plan"),
        }
    except RuntimeError as e:
        return {"success": False, "message": str(e)}
    except requests.HTTPError as e:
        data = _parse_response(response)
        return {
            "success": False,
            "message": f"Flutterwave error: {data.get('message', str(e))}",
        }
    except requests.RequestException as e:
        return {"success": False, "message": f"Flutterwave request failed: {e}"}


def cancel_subscription(subscription_id):
    """Cancel a single customer subscription."""
    url = f"{FLUTTERWAVE_BASE_URL}/subscriptions/{subscription_id}/cancel"

    try:
        response = requests.put(url, headers=_get_headers(), timeout=30)
        response.raise_for_status()
        data = _parse_response(response)

        if data.get("status") == "success":
            return {
                "success": True,
                "message": data.get("message", "Subscription cancelled"),
            }
        return {
            "success": False,
            "message": data.get("message", "Failed to cancel subscription"),
        }
    except RuntimeError as e:
        return {"success": False, "message": str(e)}
    except requests.HTTPError as e:
        data = _parse_response(response)
        return {
            "success": False,
            "message": f"Flutterwave error: {data.get('message', str(e))}",
        }
    except requests.RequestException as e:
        return {"success": False, "message": f"Flutterwave request failed: {e}"}


def verify_webhook_signature(request_body, signature):
    """
    Verify the Flutterwave webhook signature.

    Flutterwave sends the dashboard's secret hash verbatim in the
    `verif-hash` header — it is NOT an HMAC of the request body, so
    verification is a constant-time comparison against the configured
    secret. Fails closed (returns False) when either side is missing.
    `request_body` is accepted for API compatibility but is not used.
    """
    secret = settings.FLUTTERWAVE_WEBHOOK_SECRET
    if not secret or not signature:
        return False
    return hmac.compare_digest(secret.encode("utf-8"), signature.encode("utf-8"))
