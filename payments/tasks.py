from celery import shared_task

from .services import retry_pending_refunds


@shared_task
def retry_pending_refunds_task():
    """Re-submit refunds that could not be sent to Razorpay the first time."""
    return retry_pending_refunds()
