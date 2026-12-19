# orders/migrations/0037_orderproduct_sold_at_backfill.py
from django.db import migrations


def backfill_sold_at(apps, schema_editor):
    OrderProduct = apps.get_model("orders", "OrderProduct")

    # Pass 1: ordered lines whose parent Order has ordered_at — use it.
    for op in (
        OrderProduct.objects
        .filter(order__is_ordered=True, sold_at__isnull=True, order__ordered_at__isnull=False)
        .select_related("order")
    ):
        op.sold_at = op.order.ordered_at
        op.save(update_fields=["sold_at"])

    # Pass 2: ordered lines with no ordered_at — fall back to created_at.
    for op in (
        OrderProduct.objects
        .filter(order__is_ordered=True, sold_at__isnull=True)
    ):
        op.sold_at = op.created_at
        op.save(update_fields=["sold_at"])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("orders", "0036_orderproduct_sold_at"),
    ]
    operations = [
        migrations.RunPython(backfill_sold_at, noop),
    ]