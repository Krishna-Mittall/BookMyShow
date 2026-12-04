"""Background jobs (Celery).

* ``send_ticket_email``  - e-mails the PDF ticket; retried automatically with exponential back-off.
* ``release_expired_holds_task`` - periodic tidy-up of 2 minute seat holds.
* ``resend_pending_ticket_emails`` - safety net for tickets that could not even be queued.
* ``top_up_shows`` - optional (``AUTO_EXTEND_SHOWS_DAYS``): keeps the demo timetable ahead of today.
"""
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMessage
from django.db.models import F
from django.utils import timezone

from .models import Booking
from .seat_service import release_expired_holds
from .tickets import build_ticket_pdf

logger = logging.getLogger(__name__)

MAX_EMAIL_RETRIES = 5


def queue_ticket_email(booking_pk):
    """Hand the ticket e-mail to Celery and return immediately.

    Never raises: if the broker is unreachable the booking stays ``pending`` for the e-mail and the
    periodic ``resend_pending_ticket_emails`` sweep delivers it later. Booking never waits for e-mail.
    """
    try:
        send_ticket_email.delay(booking_pk)
        return True
    except Exception:                                    # broker down, timeout, ...
        logger.exception('Could not queue ticket e-mail for booking %s', booking_pk)
        return False


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=30, retry_backoff_max=900,
             retry_jitter=True, max_retries=MAX_EMAIL_RETRIES, acks_late=True)
def send_ticket_email(self, booking_pk):
    booking = (Booking.objects.select_related('user', 'show__movie__language', 'show__screen__theater__city')
               .get(pk=booking_pk))
    if booking.status != Booking.CONFIRMED or booking.ticket_email_status == Booking.EMAIL_SENT:
        return 'skipped'                                  # idempotent: duplicate / late deliveries do nothing
    if not booking.user.email:
        Booking.objects.filter(pk=booking.pk).update(
            ticket_email_status=Booking.EMAIL_FAILED, ticket_email_error='User has no e-mail address')
        return 'no-email'

    Booking.objects.filter(pk=booking.pk).update(ticket_email_attempts=F('ticket_email_attempts') + 1)
    try:
        show = booking.show
        message = EmailMessage(
            subject=f'Your ticket for {show.movie.name} - Booking {booking.booking_id}',
            body=(f'Hi {booking.user.get_username()},\n\n'
                  f'Your booking is confirmed!\n\n'
                  f'Movie:    {show.movie.name}\n'
                  f'Theater:  {show.screen.theater.name}, {show.screen.theater.city.name} ({show.screen.name})\n'
                  f'Show:     {timezone.localtime(show.start_time):%a, %d %b %Y at %I:%M %p}\n'
                  f'Seats:    {booking.seats_display}\n'
                  f'Amount:   Rs. {booking.total_amount}\n'
                  f'Booking:  {booking.booking_id}\n\n'
                  f'Your PDF ticket (with QR code) is attached. Enjoy the show!\n\n- BookMySeat'),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[booking.user.email],
        )
        message.attach(f'ticket-{booking.booking_id}.pdf', build_ticket_pdf(booking), 'application/pdf')
        message.send(fail_silently=False)
    except Exception as exc:
        final = self.request.retries >= self.max_retries
        Booking.objects.filter(pk=booking.pk).update(
            ticket_email_error=str(exc)[:1000],
            ticket_email_status=Booking.EMAIL_FAILED if final else Booking.EMAIL_PENDING)
        logger.warning('Ticket e-mail for %s failed (attempt %s): %s', booking.booking_id, self.request.retries + 1, exc)
        raise                                             # -> autoretry_for schedules the next attempt

    Booking.objects.filter(pk=booking.pk).update(
        ticket_email_status=Booking.EMAIL_SENT, ticket_emailed_at=timezone.now(), ticket_email_error='')
    return 'sent'


@shared_task
def release_expired_holds_task():
    expired, released = release_expired_holds()
    return {'expired_bookings': expired, 'released_seats': released}


@shared_task
def resend_pending_ticket_emails():
    """Queue tickets whose e-mail is still 'pending' a few minutes after the booking was confirmed."""
    now = timezone.now()
    pending = Booking.objects.filter(
        status=Booking.CONFIRMED, ticket_email_status=Booking.EMAIL_PENDING,
        confirmed_at__lt=now - timedelta(minutes=5), confirmed_at__gt=now - timedelta(days=2),
    ).values_list('pk', flat=True)[:100]
    count = 0
    for pk in pending:
        if queue_ticket_email(pk):
            count += 1
    return count


@shared_task
def top_up_shows():
    """Daily: repeat each screen's weekly timetable so a demo site always has bookable shows."""
    from .scheduling import extend_shows
    days = settings.AUTO_EXTEND_SHOWS_DAYS
    return extend_shows(days) if days > 0 else 0
