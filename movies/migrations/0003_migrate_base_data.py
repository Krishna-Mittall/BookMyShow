"""Data step: copy the base project's rows into the new structure (nothing is lost).

* ``Movie.cast`` (comma separated text)   -> ``CastMember`` rows
* old ``Theater`` rows (now ``Show``)       -> venue ``Theater`` + ``Screen`` + show price / seat totals
* ``Seat.is_booked``                        -> ``Seat.status``
* one old ``Booking`` row per seat          -> one new ``Booking`` (confirmed, one seat) linked to its seat
"""
import re

from django.db import migrations

import secrets
import string

SEAT_RE = re.compile(r'^([A-Za-z]+)(\d+)$')


def new_ref(used):
    alphabet = string.ascii_uppercase + string.digits
    while True:
        ref = 'BMS' + ''.join(secrets.choice(alphabet) for _ in range(9))
        if ref not in used:
            used.add(ref)
            return ref


def clean_up_seats(db, Seat, Booking, show):
    """Base data allowed duplicate seat numbers per show; the new schema makes (show, seat) unique.

    Seat numbers are upper-cased ('a1' -> 'A1'). A duplicate that nobody booked is dropped,
    a duplicate that carries a booking is kept under a suffixed number ('A1-2').
    """
    seen, kept = set(), []
    for seat in Seat.objects.using(db).filter(show=show).order_by('-is_booked', 'id'):
        number = seat.seat_number.strip().upper()
        if number in seen:
            if not Booking.objects.using(db).filter(seat_id=seat.pk).exists():
                seat.delete()
                continue
            suffix = 2
            while f'{number}-{suffix}' in seen:
                suffix += 1
            number = f'{number}-{suffix}'
        seen.add(number)
        seat.seat_number = number
        kept.append(seat)
    return kept


def forwards(apps, schema_editor):
    db = schema_editor.connection.alias
    Movie = apps.get_model('movies', 'Movie')
    Show = apps.get_model('movies', 'Show')
    Seat = apps.get_model('movies', 'Seat')
    Booking = apps.get_model('movies', 'Booking')
    City = apps.get_model('movies', 'City')
    Theater = apps.get_model('movies', 'Theater')
    Screen = apps.get_model('movies', 'Screen')
    Language = apps.get_model('movies', 'Language')
    CastMember = apps.get_model('movies', 'CastMember')

    city, _ = City.objects.using(db).get_or_create(name='Mumbai', defaults={'state': 'Maharashtra'})
    english, _ = Language.objects.using(db).get_or_create(name='English')

    for movie in Movie.objects.using(db).all():
        for raw in re.split(r'[,;]', movie.cast or ''):
            name = raw.strip()[:120]
            if name:
                member, _ = CastMember.objects.using(db).get_or_create(name=name, role='actor')
                movie.cast_members.add(member)
        first_show = Show.objects.using(db).filter(movie=movie).order_by('start_time').first()
        if first_show:
            movie.release_date = first_show.start_time.date()
        movie.language = english
        movie.save(update_fields=['release_date', 'language'])

    for show in Show.objects.using(db).all():
        venue, _ = Theater.objects.using(db).get_or_create(name=(show.name or 'Theater')[:255], city=city)
        seats = clean_up_seats(db, Seat, Booking, show)
        screen, _ = Screen.objects.using(db).get_or_create(
            theater=venue, name='Screen 1', defaults={'rows': 1, 'seats_per_row': max(len(seats), 1)})
        show.screen = screen
        show.price = 200
        show.total_seats = len(seats)
        show.save(update_fields=['screen', 'price', 'total_seats'])
        for seat in seats:
            match = SEAT_RE.match(seat.seat_number)
            if match:
                seat.row, seat.number = match.group(1).upper(), int(match.group(2))
            seat.status = 'booked' if seat.is_booked else 'available'
            seat.save(update_fields=['seat_number', 'row', 'number', 'status'])

    used = set()
    for old in Booking.objects.using(db).select_related('seat', 'theater'):
        old.booking_id = new_ref(used)
        old.show_id = old.theater_id
        old.status = 'confirmed'
        old.total_amount = old.theater.price
        old.seat_count = 1
        old.seats_display = old.seat.seat_number
        old.confirmed_at = old.booked_at
        old.ticket_email_status = 'sent'      # legacy bookings never had a ticket e-mail
        old.save()
        Seat.objects.using(db).filter(pk=old.seat_id).update(booking=old)


class Migration(migrations.Migration):

    dependencies = [('movies', '0002_catalogue_and_booking_schema')]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
