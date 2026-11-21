from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render

from .models import Booking
from .tickets import booking_id_from_token, build_ticket_pdf


@login_required(login_url='/login/')
def download_ticket(request, booking_id):
    """A user can download the PDF of any of their own confirmed bookings, any time."""
    booking = get_object_or_404(
        Booking.objects.select_related('user', 'show__movie__language', 'show__screen__theater__city'),
        booking_id=booking_id, user=request.user, status=Booking.CONFIRMED)
    response = HttpResponse(build_ticket_pdf(booking), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="ticket-{booking.booking_id}.pdf"'
    return response


def ticket_verify(request, token):
    """Target of the QR code: shows whether the ticket is genuine and still valid. Public, no personal data."""
    booking_id = booking_id_from_token(token)
    booking = None
    if booking_id:
        booking = (Booking.objects.select_related('show__movie', 'show__screen__theater__city')
                   .filter(booking_id=booking_id).first())
    return render(request, 'movies/ticket_verify.html', {'booking': booking},
                  status=200 if booking else 404)
