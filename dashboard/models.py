from django.db import models


class DashboardAccess(models.Model):
    """No table - only exists to carry the dashboard's permissions into Django's auth system.

    * ``dashboard.view_dashboard``  - open the analytics dashboard
    * ``dashboard.export_reports``  - download the CSV exports
    Superusers have both; give them to other staff users (or a group) in the Django admin.
    """

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ('view_dashboard', 'Can view the analytics dashboard'),
            ('export_reports', 'Can export dashboard reports as CSV'),
        ]
