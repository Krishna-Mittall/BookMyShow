"""Schema step 1: turn the base project's flat tables into a proper catalogue.

* base ``Theater`` (name + movie + time) is really a *show*  ->  renamed to ``Show``
* new ``City`` / ``Theater`` (venue) / ``Screen`` models sit above ``Show``
* ``Movie`` gets genres, language, cast members, release date, duration, certification, trailer
* ``Seat`` gets a status / hold columns, ``Booking`` becomes one row per purchase (many seats)

Old columns are kept until the data migration (0003) has copied everything across.
"""
import django.core.validators
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('movies', '0001_initial'),
    ]

    operations = [
        # --- the base "Theater" row is a show -------------------------------------------------
        migrations.RenameModel(old_name='Theater', new_name='Show'),
        migrations.RenameField(model_name='show', old_name='time', new_name='start_time'),
        migrations.RenameField(model_name='seat', old_name='theater', new_name='show'),
        migrations.AlterField(
            model_name='show', name='movie',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='shows', to='movies.movie'),
        ),
        # free the reverse accessor name "booking" for the new Seat.booking field
        migrations.AlterField(
            model_name='booking', name='seat',
            field=models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='legacy_booking', to='movies.seat'),
        ),

        # --- catalogue ------------------------------------------------------------------------
        migrations.CreateModel(
            name='Genre',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=60, unique=True)),
            ],
            options={'ordering': ['name']},
        ),
        migrations.CreateModel(
            name='Language',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=60, unique=True)),
            ],
            options={'ordering': ['name']},
        ),
        migrations.CreateModel(
            name='CastMember',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=120)),
                ('role', models.CharField(choices=[('actor', 'Actor'), ('director', 'Director'), ('producer', 'Producer'), ('music', 'Music')], default='actor', max_length=20)),
            ],
            options={'ordering': ['name']},
        ),
        migrations.CreateModel(
            name='City',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100, unique=True)),
                ('state', models.CharField(blank=True, max_length=100)),
            ],
            options={'verbose_name_plural': 'cities', 'ordering': ['name']},
        ),
        migrations.CreateModel(
            name='Theater',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=255)),
                ('address', models.CharField(blank=True, max_length=255)),
                ('city', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='theaters', to='movies.city')),
            ],
            options={'ordering': ['city__name', 'name']},
        ),
        migrations.CreateModel(
            name='Screen',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(default='Screen 1', max_length=60)),
                ('screen_format', models.CharField(choices=[('2D', '2D'), ('3D', '3D'), ('IMAX 3D', 'IMAX 3D'), ('4DX', '4DX')], default='2D', max_length=10)),
                ('rows', models.PositiveSmallIntegerField(default=8)),
                ('seats_per_row', models.PositiveSmallIntegerField(default=12)),
                ('theater', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='screens', to='movies.theater')),
            ],
            options={'ordering': ['theater__name', 'name']},
        ),

        # --- movie ----------------------------------------------------------------------------
        migrations.AddField(model_name='movie', name='genres', field=models.ManyToManyField(blank=True, related_name='movies', to='movies.genre')),
        migrations.AddField(model_name='movie', name='language', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='movies', to='movies.language')),
        migrations.AddField(model_name='movie', name='cast_members', field=models.ManyToManyField(blank=True, related_name='movies', to='movies.castmember')),
        migrations.AddField(model_name='movie', name='release_date', field=models.DateField(db_index=True, default=django.utils.timezone.localdate)),
        migrations.AddField(model_name='movie', name='duration_minutes', field=models.PositiveSmallIntegerField(default=120)),
        migrations.AddField(model_name='movie', name='certification', field=models.CharField(choices=[('U', 'U - Suitable for all ages'), ('UA', 'UA - Parental guidance for children under 12'), ('A', 'A - Adults only (18+)'), ('S', 'S - Restricted to special audiences')], default='UA', max_length=3)),
        migrations.AddField(model_name='movie', name='trailer_url', field=models.URLField(blank=True)),
        migrations.AddField(model_name='movie', name='rating_count', field=models.PositiveIntegerField(default=0, editable=False)),
        migrations.AddField(model_name='movie', name='created_at', field=models.DateTimeField(default=django.utils.timezone.now, editable=False)),
        migrations.AlterField(model_name='movie', name='rating', field=models.DecimalField(decimal_places=1, default=0, editable=False, max_digits=3)),
        migrations.CreateModel(
            name='MoviePoster',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('image', models.ImageField(upload_to='movies/posters/')),
                ('caption', models.CharField(blank=True, max_length=120)),
                ('position', models.PositiveSmallIntegerField(default=0)),
                ('movie', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='posters', to='movies.movie')),
            ],
            options={'ordering': ['position', 'id']},
        ),

        # --- show -----------------------------------------------------------------------------
        migrations.AddField(model_name='show', name='screen', field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='shows', to='movies.screen')),
        migrations.AddField(model_name='show', name='price', field=models.DecimalField(decimal_places=2, default=250, max_digits=8)),
        migrations.AddField(model_name='show', name='total_seats', field=models.PositiveSmallIntegerField(default=0, editable=False)),

        # --- seat -----------------------------------------------------------------------------
        migrations.AddField(model_name='seat', name='row', field=models.CharField(blank=True, max_length=3)),
        migrations.AddField(model_name='seat', name='number', field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name='seat', name='status', field=models.CharField(choices=[('available', 'Available'), ('reserved', 'Reserved'), ('booked', 'Booked')], default='available', max_length=10)),
        migrations.AddField(model_name='seat', name='reserved_by', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='held_seats', to=settings.AUTH_USER_MODEL)),
        migrations.AddField(model_name='seat', name='reserved_until', field=models.DateTimeField(blank=True, null=True)),

        # --- booking (one row per purchase) ---------------------------------------------------
        migrations.AddField(model_name='booking', name='booking_id', field=models.CharField(editable=False, max_length=14, null=True)),
        migrations.AddField(model_name='booking', name='show', field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='bookings', to='movies.show')),
        migrations.AddField(model_name='booking', name='status', field=models.CharField(choices=[('pending', 'Pending payment'), ('confirmed', 'Confirmed'), ('cancelled', 'Cancelled'), ('failed', 'Payment failed'), ('expired', 'Expired')], default='pending', max_length=10)),
        migrations.AddField(model_name='booking', name='total_amount', field=models.DecimalField(decimal_places=2, default=0, max_digits=10)),
        migrations.AddField(model_name='booking', name='seat_count', field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name='booking', name='seats_display', field=models.CharField(blank=True, max_length=255)),
        migrations.AddField(model_name='booking', name='expires_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='booking', name='confirmed_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='booking', name='cancelled_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='booking', name='ticket_email_status', field=models.CharField(choices=[('pending', 'Pending'), ('sent', 'Sent'), ('failed', 'Failed')], default='pending', max_length=10)),
        migrations.AddField(model_name='booking', name='ticket_email_attempts', field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name='booking', name='ticket_email_error', field=models.TextField(blank=True)),
        migrations.AddField(model_name='booking', name='ticket_emailed_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='seat', name='booking', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='seats', to='movies.booking')),

        # --- reviews, reports, viewing history ------------------------------------------------
        migrations.CreateModel(
            name='Review',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('rating', models.PositiveSmallIntegerField(validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(10)])),
                ('text', models.TextField(blank=True, max_length=2000)),
                ('is_verified', models.BooleanField(default=False)),
                ('is_edited', models.BooleanField(default=False)),
                ('is_hidden', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('booking', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='reviews', to='movies.booking')),
                ('movie', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='reviews', to='movies.movie')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='reviews', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.CreateModel(
            name='ReviewReport',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('reason', models.CharField(choices=[('spam', 'Spam or advertising'), ('abusive', 'Abusive or hateful'), ('spoiler', 'Contains spoilers'), ('other', 'Something else')], default='other', max_length=10)),
                ('details', models.CharField(blank=True, max_length=300)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('is_resolved', models.BooleanField(default=False)),
                ('reporter', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='review_reports', to=settings.AUTH_USER_MODEL)),
                ('review', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='reports', to='movies.review')),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.CreateModel(
            name='RecentlyViewed',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('viewed_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('movie', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to='movies.movie')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='recently_viewed', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name_plural': 'recently viewed'},
        ),
    ]
