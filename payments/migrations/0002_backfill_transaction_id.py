from django.db import migrations
from django.db.models import F


def backfill(apps, schema_editor):
    Payment = apps.get_model('payments', 'Payment')
    Payment.objects.filter(transaction_id='').update(transaction_id=F('razorpay_order_id'))


class Migration(migrations.Migration):
    dependencies = [('payments', '0001_initial')]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
