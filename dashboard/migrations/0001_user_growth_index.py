from django.db import migrations


class Migration(migrations.Migration):
    """Index used by the dashboard's user-growth report (auth_user has no index on date_joined)."""

    dependencies = [('auth', '0012_alter_user_first_name_max_length')]

    operations = [
        migrations.RunSQL(
            sql='CREATE INDEX IF NOT EXISTS auth_user_date_joined_idx ON auth_user (date_joined)',
            reverse_sql='DROP INDEX IF EXISTS auth_user_date_joined_idx',
        ),
    ]
