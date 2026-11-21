from django.contrib import admin

from .models import Payment, Refund, WebhookEvent


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ['razorpay_order_id', 'transaction_id', 'booking', 'amount', 'status', 'method', 'attempt', 'created_at']
    list_filter = ['status', 'method']
    search_fields = ['razorpay_order_id', 'razorpay_payment_id', 'transaction_id', 'booking__booking_id', 'booking__user__username']
    list_select_related = ['booking']
    raw_id_fields = ['booking']
    readonly_fields = ['created_at', 'updated_at', 'paid_at']


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ['payment', 'amount', 'status', 'razorpay_refund_id', 'reason', 'created_at']
    list_filter = ['status']
    search_fields = ['razorpay_refund_id', 'payment__razorpay_order_id', 'payment__booking__booking_id']
    raw_id_fields = ['payment']


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    list_display = ['event_id', 'event_type', 'processed', 'received_at']
    list_filter = ['processed', 'event_type']
    search_fields = ['event_id']
    readonly_fields = ['received_at']
