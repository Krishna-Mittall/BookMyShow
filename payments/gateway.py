"""Thin wrapper around Razorpay so the rest of the code (and the tests) never touch the SDK directly.

Signature checks are plain HMAC-SHA256 (exactly what Razorpay documents), done with
``hmac.compare_digest`` so they can run without any network access.
"""
import hashlib
import hmac
import logging
from decimal import Decimal

from django.conf import settings

logger = logging.getLogger(__name__)


class GatewayError(Exception):
    pass


def is_configured():
    return bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)


def to_paise(amount):
    return int((Decimal(amount) * 100).quantize(Decimal('1')))


def _client():
    import razorpay
    if not is_configured():
        raise GatewayError('Razorpay keys are not configured.')
    return razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))


def _hmac_hex(secret, message):
    return hmac.new(secret.encode(), message.encode() if isinstance(message, str) else message, hashlib.sha256).hexdigest()


def verify_payment_signature(order_id, payment_id, signature):
    """Checkout callback signature: HMAC_SHA256(order_id|payment_id, key_secret)."""
    if not (order_id and payment_id and signature and settings.RAZORPAY_KEY_SECRET):
        return False
    expected = _hmac_hex(settings.RAZORPAY_KEY_SECRET, f'{order_id}|{payment_id}')
    return hmac.compare_digest(expected, signature)


def verify_webhook_signature(raw_body, signature):
    """Webhook signature: HMAC_SHA256(raw request body, webhook_secret)."""
    if not (signature and settings.RAZORPAY_WEBHOOK_SECRET):
        return False
    expected = _hmac_hex(settings.RAZORPAY_WEBHOOK_SECRET, raw_body)
    return hmac.compare_digest(expected, signature)


def create_order(amount, receipt, notes=None):
    try:
        return _client().order.create({
            'amount': to_paise(amount), 'currency': 'INR', 'receipt': receipt, 'notes': notes or {},
        })
    except GatewayError:
        raise
    except Exception as exc:                      # network / API errors
        logger.exception('Razorpay order creation failed')
        raise GatewayError(str(exc)) from exc


def fetch_payment(payment_id):
    try:
        return _client().payment.fetch(payment_id)
    except GatewayError:
        raise
    except Exception as exc:
        logger.exception('Razorpay payment fetch failed')
        raise GatewayError(str(exc)) from exc


def refund_payment(payment_id, amount, notes=None):
    try:
        return _client().payment.refund(payment_id, {'amount': to_paise(amount), 'notes': notes or {}})
    except GatewayError:
        raise
    except Exception as exc:
        logger.exception('Razorpay refund failed')
        raise GatewayError(str(exc)) from exc
