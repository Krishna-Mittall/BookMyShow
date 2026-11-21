from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('dashboard', '0001_user_growth_index')]

    operations = [
        migrations.CreateModel(
            name='DashboardAccess',
            fields=[('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'))],
            options={
                'permissions': [('view_dashboard', 'Can view the analytics dashboard'),
                                ('export_reports', 'Can export dashboard reports as CSV')],
                'managed': False,
                'default_permissions': (),
            },
        ),
    ]
