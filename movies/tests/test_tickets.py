from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from bookmyseat.testing import EagerCelery, make_show, make_user
from movies.models import Booking
from movies.seat_service import reserve_seats
from movies.tasks import (queue_ticket_email, resend_pending_ticket_emails, send_ticket_email)
from movies.tickets import (booking_id_from_token, build_ticket_pdf, payment_reference, verification_token,
                            verification_url)
from payments.models import Payment


def confirmed_booking(user=None, price=250, seats=2, **show_kwargs):
    user = user or make_user('alice')
    show = make_show(price=price, rows=2, seats_per_row=5, **show_kwargs)
    booking = reserve_seats(user, show, list(show.seats.values_list('id', flat=True).order_by('id')[:seats]))
    booking.status = Booking.CONFIRMED
    booking.confirmed_at = timezone.now()
    booking.save()
    booking.seats.update(status='booked')
    Payment.objects.create(booking=booking, razorpay_order_id='order_1', razorpay_payment_id='pay_123',
                           transaction_id='pay_123', amount=booking.total_amount, status=Payment.SUCCESS,
                           paid_at=timezone.now())
    return booking


@override_settings(SITE_URL='https://bms.example')
class TicketPdfTests(TestCase):
    def test_pdf_is_generated_with_qr_and_payment_reference(self):
        booking = confirmed_booking()
        pdf = build_ticket_pdf(booking)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 2000)
        self.assertEqual(payment_reference(booking), 'pay_123')
        self.assertIn(b'/Image', pdf)                       # the QR code image is embedded

    def test_qr_token_roundtrip_and_tamper_detection(self):
        booking = confirmed_booking()
        token = verification_token(booking)
        self.assertEqual(booking_id_from_token(token), booking.booking_id)
        self.assertIsNone(booking_id_from_token(token[:-2] + 'xx'))
        self.assertIsNone(booking_id_from_token('BMSFAKE:abc'))
        self.assertTrue(verification_url(booking).startswith('https://bms.example/movies/ticket/verify/'))

    def test_verify_page(self):
        booking = confirmed_booking()
        ok = self.client.get(f'/movies/ticket/verify/{verification_token(booking)}/')
        self.assertContains(ok, 'Valid ticket')
        self.assertContains(ok, booking.booking_id)
        self.assertNotContains(ok, 'alice@example.com')     # no personal data on a public page
        Booking.objects.filter(pk=booking.pk).update(status=Booking.CANCELLED)
        self.assertContains(self.client.get(f'/movies/ticket/verify/{verification_token(booking)}/'), 'Not valid')
        bad = self.client.get('/movies/ticket/verify/BMSXXXXXXXXXX:tampered/')
        self.assertEqual(bad.status_code, 404)

    def test_download_only_for_owner_and_confirmed(self):
        booking = confirmed_booking()
        url = f'/movies/ticket/{booking.booking_id}/download/'
        self.assertEqual(self.client.get(url).status_code, 302)           # anonymous -> login
        self.client.force_login(make_user('mallory'))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(booking.user)
        resp = self.client.get(url)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertIn(booking.booking_id, resp['Content-Disposition'])
        self.assertTrue(resp.content.startswith(b'%PDF'))
        Booking.objects.filter(pk=booking.pk).update(status=Booking.CANCELLED)
        self.assertEqual(self.client.get(url).status_code, 404)


class TicketEmailTests(EagerCelery, TestCase):
    def test_email_sent_with_pdf_and_marked_sent(self):
        booking = confirmed_booking()
        send_ticket_email.delay(booking.pk)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertIn(booking.booking_id, msg.subject)
        self.assertEqual(msg.attachments[0][0], f'ticket-{booking.booking_id}.pdf')
        booking.refresh_from_db()
        self.assertEqual((booking.ticket_email_status, booking.ticket_email_attempts), ('sent', 1))
        self.assertIsNotNone(booking.ticket_emailed_at)

    def test_resending_an_already_sent_ticket_does_nothing(self):
        booking = confirmed_booking()
        send_ticket_email.delay(booking.pk)
        send_ticket_email.delay(booking.pk)
        self.assertEqual(len(mail.outbox), 1)

    def test_failed_delivery_is_retried_automatically_until_it_succeeds(self):
        booking = confirmed_booking()
        calls = {'n': 0}
        real_send = mail.EmailMessage.send

        def flaky(self_, fail_silently=False):
            calls['n'] += 1
            if calls['n'] < 3:
                raise ConnectionError('SMTP server unreachable')
            return real_send(self_, fail_silently)

        # Celery's eager mode honours retry(): each failed attempt is re-run (with the back-off ignored)
        with mock.patch.object(mail.EmailMessage, 'send', flaky):
            result = send_ticket_email.apply(args=[booking.pk])
        self.assertTrue(result.successful(), result.traceback)
        self.assertEqual(calls['n'], 3)
        self.assertEqual(len(mail.outbox), 1)
        booking.refresh_from_db()
        self.assertEqual(booking.ticket_email_status, 'sent')
        self.assertEqual(booking.ticket_email_attempts, 3)

    def test_retries_exhausted_marks_failed_with_error(self):
        booking = confirmed_booking()
        with mock.patch.object(mail.EmailMessage, 'send', side_effect=ConnectionError('down')):
            result = send_ticket_email.apply(args=[booking.pk], retries=send_ticket_email.max_retries)
        self.assertTrue(result.failed())
        booking.refresh_from_db()
        self.assertEqual(booking.ticket_email_status, 'failed')
        self.assertIn('down', booking.ticket_email_error)

    def test_user_without_email_is_marked_failed_without_crashing(self):
        user = make_user('noemail')
        user.email = ''
        user.save()
        booking = confirmed_booking(user=user)
        send_ticket_email.delay(booking.pk)
        booking.refresh_from_db()
        self.assertEqual(booking.ticket_email_status, 'failed')


class QueueNeverBlocksBookingTests(TestCase):
    def test_broker_down_does_not_raise_and_sweep_recovers_later(self):
        booking = confirmed_booking()
        with mock.patch('movies.tasks.send_ticket_email.delay', side_effect=ConnectionError('redis down')):
            self.assertFalse(queue_ticket_email(booking.pk))          # swallowed, booking flow continues
        booking.refresh_from_db()
        self.assertEqual(booking.ticket_email_status, 'pending')
        Booking.objects.filter(pk=booking.pk).update(confirmed_at=timezone.now() - timezone.timedelta(minutes=10))
        with mock.patch('movies.tasks.send_ticket_email.delay') as delay:
            self.assertEqual(resend_pending_ticket_emails(), 1)
            delay.assert_called_once_with(booking.pk)

    def test_confirmation_flow_survives_broker_outage(self):
        from payments.services import confirm_booking_payment
        user = make_user('bob')
        show = make_show(rows=1, seats_per_row=3)
        booking = reserve_seats(user, show, list(show.seats.values_list('id', flat=True)[:1]))
        payment = Payment.objects.create(booking=booking, razorpay_order_id='order_9', amount=booking.total_amount,
                                         transaction_id='order_9')
        with mock.patch('movies.tasks.send_ticket_email.delay', side_effect=ConnectionError('redis down')), \
                self.captureOnCommitCallbacks(execute=True):
            result = confirm_booking_payment(payment.pk, 'pay_ok')
        self.assertEqual(result.outcome, 'confirmed')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.CONFIRMED)
