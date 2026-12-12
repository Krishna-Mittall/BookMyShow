from django.db import models

from movies.models import Booking


class Payment(models.Model):
    """One Razorpay order / payment attempt for a booking. A booking can have several (retries)."""
    CREATED, SUCCESS, FAILED, CANCELLED, REFUNDED = 'created', 'success', 'failed', 'cancelled', 'refunded'
    STATUS_CHOICES = [
        (CREATED, 'Created'),
        (SUCCESS, 'Successful'),
        (FAILED, 'Failed'),
        (CANCELLED, 'Cancelled'),
        (REFUNDED, 'Refunded'),
    ]

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='payments')
    provider = models.CharField(max_length=20, default='razorpay')
    razorpay_order_id = models.CharField(max_length=64, unique=True)
    razorpay_payment_id = models.CharField(max_length=64, null=True, blank=True, unique=True)
    razorpay_signature = models.CharField(max_length=128, blank=True)
    transaction_id = models.CharField(max_length=64, blank=True, db_index=True,
                                      help_text='Razorpay payment id (falls back to the order id until a payment exists)')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default='INR')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=CREATED)
    method = models.CharField(max_length=30, blank=True)
    attempt = models.PositiveSmallIntegerField(default=1)
    failure_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['booking', 'status'], name='payment_booking_status_idx'),
            models.Index(fields=['status', 'paid_at'], name='payment_status_paid_idx'),
        ]

    def save(self, *args, **kwargs):
        if not self.transaction_id:                       # every transaction always carries an id (the order id until a payment id exists)
            self.transaction_id = self.razorpay_order_id
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = set(kwargs['update_fields']) | {'transaction_id'}
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.razorpay_order_id} ({self.status})'

    @property
    def reference(self):
        return self.transaction_id or self.razorpay_order_id


class Refund(models.Model):
    PENDING, PROCESSED, FAILED = 'pending', 'processed', 'failed'
    STATUS_CHOICES = [(PENDING, 'Pending'), (PROCESSED, 'Processed'), (FAILED, 'Failed')]

    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name='refunds')
    razorpay_refund_id = models.CharField(max_length=64, null=True, blank=True, unique=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PENDING)
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'created_at'], name='refund_status_created_idx')]

    def __str__(self):
        return f'Refund {self.amount} for {self.payment.razorpay_order_id} ({self.status})'


class WebhookEvent(models.Model):
    """Every verified Razorpay webhook delivery; the unique event id makes processing idempotent."""
    event_id = models.CharField(max_length=100, unique=True)
    event_type = models.CharField(max_length=60)
    payload = models.JSONField(default=dict)
    received_at = models.DateTimeField(auto_now_add=True)
    processed = models.BooleanField(default=False)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ['-received_at']

    def __str__(self):
        return f'{self.event_type} {self.event_id}'
