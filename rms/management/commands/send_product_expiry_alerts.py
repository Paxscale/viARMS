from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from rms.models import Product, ProductExpiryAlert
from rms.notification_delivery import create_admin_notification


class Command(BaseCommand):
    help = "Queue one-time expiry warnings and expired-stock loss alerts."

    def handle(self, *args, **options):
        today = timezone.localdate()
        soon_until = today + timedelta(days=30)
        soon_products = Product.objects.filter(
            is_active=True,
            stock_quantity__gt=0,
            expiry_date__gt=today,
            expiry_date__lte=soon_until,
            shop__tenant_owner__isnull=False,
        ).select_related('shop')
        expired_products = Product.objects.filter(
            is_active=True,
            stock_quantity__gt=0,
            expiry_date__lte=today,
            shop__tenant_owner__isnull=False,
        ).select_related('shop')

        soon_count = sum(
            self._queue_alert(product, 'SOON') for product in soon_products.iterator()
        )
        expired_count = sum(
            self._queue_alert(product, 'EXPIRED') for product in expired_products.iterator()
        )
        self.stdout.write(self.style.SUCCESS(
            f"Expiry warnings queued: {soon_count}; expired-product loss alerts queued: {expired_count}."
        ))

    @staticmethod
    def _queue_alert(product, alert_type):
        with transaction.atomic():
            alert, created = ProductExpiryAlert.objects.get_or_create(
                product=product,
                expiry_date=product.expiry_date,
                alert_type=alert_type,
            )
            if not created:
                return 0

            expiry_label = 'expires soon' if alert_type == 'SOON' else 'has expired'
            loss_value = product.cost_price * product.stock_quantity
            shop_name = product.shop.name if product.shop_id else 'Unassigned shop'
            title = (
                f"Product expiry warning: {product.name}"
                if alert_type == 'SOON'
                else f"Expired product: {product.name}"
            )
            message = (
                f"{product.name} {expiry_label} on {product.expiry_date:%b %d, %Y}. "
                f"Branch: {shop_name}; SKU: {product.sku}; batch: {product.batch_number or 'N/A'}; "
                f"stock remaining: {product.stock_quantity}; unit cost: ₦{product.cost_price:,.2f}; "
                f"{'estimated stock value at risk' if alert_type == 'SOON' else 'estimated cost-value loss'}: "
                f"₦{loss_value:,.2f}."
            )
            notification = create_admin_notification(
                title=title,
                message=message,
                notification_type='WARNING' if alert_type == 'SOON' else 'URGENT',
                target_tenant=product.shop.tenant_owner,
                email_all_tenant_users=True,
            )
            alert.notification = notification
            alert.save(update_fields=['notification'])
            return 1
