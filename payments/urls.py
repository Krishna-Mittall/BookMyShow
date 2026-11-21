from django.urls import path

from . import views

urlpatterns = [
    path('checkout/<str:booking_id>/', views.checkout, name='checkout'),
    path('success/<str:booking_id>/', views.payment_success, name='payment_success'),
    path('verify/', views.payment_verify, name='payment_verify'),
    path('failed/', views.payment_failed, name='payment_failed'),
    path('cancelled/', views.payment_cancelled, name='payment_cancelled'),
    path('retry/<str:booking_id>/', views.payment_retry, name='payment_retry'),
    path('cancel-booking/<str:booking_id>/', views.booking_cancel, name='booking_cancel'),
    path('webhook/razorpay/', views.razorpay_webhook, name='razorpay_webhook'),
]
