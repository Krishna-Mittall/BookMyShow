"""PDF e-ticket with a QR code (Task 2). Pure Python (reportlab + qrcode) so it runs on serverless hosts."""
import io

import qrcode
from django.conf import settings
from django.core import signing
from django.urls import reverse
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

TICKET_SALT = 'bookmyseat.ticket'


def verification_token(booking):
    return signing.Signer(salt=TICKET_SALT).sign(booking.booking_id)


def booking_id_from_token(token):
    """Booking reference from a QR token, or None if the token was tampered with."""
    try:
        return signing.Signer(salt=TICKET_SALT).unsign(token)
    except signing.BadSignature:
        return None


def verification_url(booking):
    return settings.SITE_URL + reverse('ticket_verify', args=[verification_token(booking)])


def _qr_image(data):
    qr = qrcode.QRCode(box_size=8, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    buffer = io.BytesIO()
    qr.make_image(fill_color='black', back_color='white').save(buffer, format='PNG')
    buffer.seek(0)
    return ImageReader(buffer)


def payment_reference(booking):
    payment = booking.payments.filter(status__in=['success', 'refunded']).order_by('-paid_at').first()
    return (payment.transaction_id or payment.razorpay_order_id) if payment else '-'


def build_ticket_pdf(booking):
    """Return the ticket as PDF bytes."""
    show, movie = booking.show, booking.show.movie
    theater, screen = show.screen.theater, show.screen
    start = timezone.localtime(show.start_time)

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle(f'Ticket {booking.booking_id}')
    width, height = A4
    left, right = 20 * mm, width - 20 * mm
    top = height - 25 * mm

    # header band
    pdf.setFillColor(colors.HexColor('#212529'))
    pdf.rect(0, height - 22 * mm, width, 22 * mm, stroke=0, fill=1)
    pdf.setFillColor(colors.white)
    pdf.setFont('Helvetica-Bold', 18)
    pdf.drawString(left, height - 14 * mm, 'BookMySeat')
    pdf.setFont('Helvetica', 10)
    pdf.drawRightString(right, height - 14 * mm, 'E-TICKET  |  Admit ' + str(booking.seat_count))

    # movie title
    y = top - 12 * mm
    pdf.setFillColor(colors.HexColor('#212529'))
    pdf.setFont('Helvetica-Bold', 24)
    title = movie.name if len(movie.name) <= 34 else movie.name[:31] + '...'
    pdf.drawString(left, y, title)
    pdf.setFont('Helvetica', 10)
    pdf.setFillColor(colors.HexColor('#6c757d'))
    meta = ' | '.join(filter(None, [movie.language.name if movie.language else '', movie.certification,
                                    movie.duration_display, screen.screen_format]))
    pdf.drawString(left, y - 6 * mm, meta)

    # details
    rows = [
        ('Theater', f'{theater.name}, {theater.city.name}'),
        ('Screen', screen.name),
        ('Date', start.strftime('%A, %d %B %Y')),
        ('Show time', start.strftime('%I:%M %p')),
        ('Seats', booking.seats_display),
        ('Tickets', str(booking.seat_count)),
        ('Amount paid', f'Rs. {booking.total_amount:,.2f}'),
        ('Booking ID', booking.booking_id),
        ('Payment reference', payment_reference(booking)),
    ]
    qr_left = right - 52 * mm
    y -= 20 * mm
    for label, value in rows:
        pdf.setFillColor(colors.HexColor('#6c757d'))
        pdf.setFont('Helvetica', 9)
        pdf.drawString(left, y, label.upper())
        pdf.setFillColor(colors.black)
        font_size = 13 if label in ('Seats', 'Booking ID') else 11
        if label == 'Seats' and len(str(value)) > 40:
            font_size = 10                                   # many seats: smaller type, every seat still printed
        pdf.setFont('Helvetica-Bold', font_size)
        # the value column ends before the QR code; long values (a long seat list) wrap onto further lines
        lines = simpleSplit(str(value), 'Helvetica-Bold', font_size, qr_left - (left + 42 * mm) - 4 * mm) or ['']
        for index, line in enumerate(lines):
            pdf.drawString(left + 42 * mm, y - index * (font_size * 0.42 + 1.2) * mm * 0.8, line)
        y -= 9 * mm + (len(lines) - 1) * (font_size * 0.42 + 1.2) * mm * 0.8

    # QR code
    qr_size = 52 * mm
    qr_x, qr_y = qr_left, top - 22 * mm - qr_size
    pdf.drawImage(_qr_image(verification_url(booking)), qr_x, qr_y, qr_size, qr_size)
    pdf.setFont('Helvetica', 8)
    pdf.setFillColor(colors.HexColor('#6c757d'))
    pdf.drawCentredString(qr_x + qr_size / 2, qr_y - 4 * mm, 'Scan at the entrance to verify')

    # tear line + notes
    y -= 4 * mm
    pdf.setDash(3, 3)
    pdf.setStrokeColor(colors.HexColor('#adb5bd'))
    pdf.line(left, y, right, y)
    pdf.setDash()
    y -= 8 * mm
    pdf.setFont('Helvetica', 9)
    for line in ('Please arrive at least 15 minutes before the show and show this ticket (printed or on your phone).',
                 f'Booked on {timezone.localtime(booking.confirmed_at or booking.booked_at):%d %b %Y, %I:%M %p}. '
                 f'Cancellation is allowed up to {settings.CANCELLATION_CUTOFF_HOURS} hours before the show.'):
        pdf.drawString(left, y, line)
        y -= 5 * mm

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
