"""Schema step 2: drop the columns that the data migration replaced and tighten constraints."""
import django.db.models.deletion
from django.db import migrations, models

import movies.models


class Migration(migrations.Migration):

    dependencies = [('movies', '0003_migrate_base_data')]

    operations = [
        migrations.RemoveField(model_name='booking', name='seat'),
        migrations.RemoveField(model_name='booking', name='movie'),
        migrations.RemoveField(model_name='booking', name='theater'),
        migrations.RemoveField(model_name='seat', name='is_booked'),
        migrations.RemoveField(model_name='show', name='name'),
        migrations.RemoveField(model_name='movie', name='cast'),
        migrations.AlterField(
            model_name='show', name='screen',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='shows', to='movies.screen'),
        ),
        migrations.AlterField(
            model_name='booking', name='show',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='bookings', to='movies.show'),
        ),
        migrations.AlterField(
            model_name='booking', name='booking_id',
            field=models.CharField(default=movies.models.generate_booking_ref, editable=False, max_length=14, unique=True),
        ),
    ]
