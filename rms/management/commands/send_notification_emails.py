"""Deliver queued notification emails and retain failures for retry."""

from datetime import timedelta
from io import BytesIO
import json
import logging

from django.conf import settings
from django.core.mail import EmailMessage, send_mail
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from requests.exceptions import RequestException

from rms.models import NotificationEmail, NotificationPushDelivery, Product, PushSubscription, StockInReport

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Send queued notification emails, retrying transient failures."

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)
        parser.add_argument('--retry-failed', action='store_true')

    def handle(self, *args, **options):
        if options['retry_failed']:
            NotificationEmail.objects.filter(status='FAILED').update(
                status='PENDING', attempts=0, last_error='', next_attempt_at=timezone.now()
            )
            StockInReport.objects.filter(status='FAILED').update(
                status='PENDING', attempts=0, last_error='', next_attempt_at=timezone.now()
            )
            NotificationPushDelivery.objects.filter(status='FAILED').update(
                status='PENDING', attempts=0, last_error='', next_attempt_at=timezone.now()
            )

        sent = failed = 0
        due_ids = list(NotificationEmail.objects.filter(
            status='PENDING', next_attempt_at__lte=timezone.now()
        ).order_by('created_at').values_list('id', flat=True)[:max(1, options['limit'])])

        for email_id in due_ids:
            with transaction.atomic():
                delivery = NotificationEmail.objects.select_for_update().filter(
                    pk=email_id, status='PENDING', next_attempt_at__lte=timezone.now()
                ).first()
                if not delivery:
                    continue
                delivery.attempts += 1
                try:
                    accepted = send_mail(
                        delivery.subject,
                        delivery.message,
                        None,
                        [delivery.recipient],
                        fail_silently=False,
                    )
                    if accepted != 1:
                        raise RuntimeError('The configured email backend did not accept the message.')
                    delivery.status = 'SENT'
                    delivery.sent_at = timezone.now()
                    delivery.last_error = ''
                    sent += 1
                except Exception as exc:
                    delivery.last_error = str(exc)[:2000]
                    if delivery.attempts >= 5:
                        delivery.status = 'FAILED'
                        failed += 1
                    else:
                        # Retry after 2, 4, 8, then 16 minutes.
                        delivery.next_attempt_at = timezone.now() + timedelta(
                            minutes=2 ** delivery.attempts
                        )
                delivery.save(update_fields=[
                    'attempts', 'status', 'sent_at', 'last_error', 'next_attempt_at'
                ])

        remaining = NotificationEmail.objects.filter(status='PENDING').count()
        stock_sent, stock_failed = self._send_stock_reports(
            limit=max(1, options['limit'])
        )
        stock_pending = StockInReport.objects.filter(status='PENDING').count()
        push_sent, push_failed, push_pending, push_paused_reason = self._send_push_deliveries(
            limit=max(1, options['limit'])
        )
        push_status = f" (delivery paused: {push_paused_reason})" if push_paused_reason else ''
        self.stdout.write(
            f"Notification emails sent: {sent}; permanently failed: {failed}; pending: {remaining}. "
            f"Stock reports sent: {stock_sent}; permanently failed: {stock_failed}; pending: {stock_pending}. "
            f"Push notifications sent: {push_sent}; permanently failed: {push_failed}; "
            f"pending: {push_pending}{push_status}."
        )

    def _send_push_deliveries(self, *, limit):
        if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
            return 0, 0, NotificationPushDelivery.objects.filter(status='PENDING').count(), 'VAPID is not configured'
        try:
            from pywebpush import WebPushException, webpush
        except ImportError:
            return (
                0,
                0,
                NotificationPushDelivery.objects.filter(status='PENDING').count(),
                'pywebpush is not installed',
            )

        sent = failed = 0
        due_ids = list(NotificationPushDelivery.objects.filter(
            status='PENDING', next_attempt_at__lte=timezone.now()
        ).order_by('created_at').values_list('id', flat=True)[:limit])

        for delivery_id in due_ids:
            with transaction.atomic():
                delivery = NotificationPushDelivery.objects.select_for_update().select_related(
                    'notification', 'user'
                ).filter(
                    pk=delivery_id, status='PENDING', next_attempt_at__lte=timezone.now()
                ).first()
                if not delivery:
                    continue
                subscriptions = list(PushSubscription.objects.filter(user=delivery.user))
                if not subscriptions:
                    delivery.status = 'SKIPPED'
                    delivery.last_error = 'No active browser push subscription.'
                    delivery.save(update_fields=['status', 'last_error'])
                    continue

                delivery.attempts += 1
                body = delivery.notification.message
                payload = json.dumps({
                    'title': delivery.notification.title,
                    'body': body,
                    'url': '/products/expired/' if delivery.notification.notification_type == 'URGENT' else '/products/',
                })
                delivered = False
                retryable_errors = []
                permanent_errors = []
                expired_subscriptions = 0
                for subscription in subscriptions:
                    try:
                        webpush(
                            subscription_info={
                                'endpoint': subscription.endpoint,
                                'keys': {
                                    'p256dh': subscription.p256dh,
                                    'auth': subscription.auth,
                                },
                            },
                            data=payload,
                            vapid_private_key=settings.VAPID_PRIVATE_KEY,
                            vapid_claims={'sub': settings.VAPID_SUBJECT},
                            timeout=settings.WEB_PUSH_TIMEOUT,
                        )
                        delivered = True
                    except (WebPushException, RequestException) as exc:
                        response = exc.response
                        status_code = response.status_code if response is not None else None
                        error = str(exc)[:500]
                        if status_code in (404, 410):
                            subscription.delete()
                            expired_subscriptions += 1
                        elif status_code is None or status_code == 429 or status_code >= 500:
                            retryable_errors.append(error)
                        else:
                            permanent_errors.append(error)

                if delivered:
                    delivery.status = 'SENT'
                    delivery.sent_at = timezone.now()
                    delivery.last_error = '; '.join(retryable_errors + permanent_errors)[:2000]
                    sent += 1
                elif retryable_errors and delivery.attempts < 5:
                    delivery.last_error = '; '.join(retryable_errors)[:2000]
                    delivery.next_attempt_at = timezone.now() + timedelta(
                        minutes=2 ** delivery.attempts
                    )
                elif expired_subscriptions == len(subscriptions) and not permanent_errors:
                    delivery.status = 'SKIPPED'
                    delivery.last_error = 'All browser push subscriptions have expired.'
                else:
                    errors = retryable_errors + permanent_errors
                    delivery.last_error = '; '.join(errors)[:2000]
                    delivery.status = 'FAILED'
                    failed += 1
                delivery.save(update_fields=[
                    'attempts', 'status', 'sent_at', 'last_error', 'next_attempt_at'
                ])
                if retryable_errors or permanent_errors:
                    logger.warning(
                        'Push delivery %s had endpoint errors: %s',
                        delivery.pk,
                        delivery.last_error,
                    )

        pending = NotificationPushDelivery.objects.filter(status='PENDING').count()
        return sent, failed, pending, ''

    def _send_stock_reports(self, *, limit):
        sent = failed = 0
        due_ids = list(StockInReport.objects.filter(
            status='PENDING', next_attempt_at__lte=timezone.now()
        ).order_by('created_at').values_list('id', flat=True)[:limit])
        for report_id in due_ids:
            with transaction.atomic():
                report = StockInReport.objects.select_for_update().filter(
                    pk=report_id, status='PENDING', next_attempt_at__lte=timezone.now()
                ).first()
                if not report:
                    continue
                report.attempts += 1
                try:
                    if not report.recipient:
                        raise RuntimeError('The tenant admin account has no email address.')
                    movements = list(report.movements.all())
                    if not movements and not report.include_inventory_snapshot:
                        raise RuntimeError('The stock report has no stock movement rows.')
                    attachment = self._build_stock_workbook(report, movements)
                    if report.include_inventory_snapshot:
                        subject = 'viARMS inventory backup'
                        body = (
                            "Attached is the current categorized inventory snapshot for your viARMS account. "
                            "It includes quantities, unit costs, total cost values, selling prices, and retail values."
                        )
                    else:
                        first = movements[0]
                        subject = f"viARMS stock updated: {first.product_name}"
                        if len(movements) > 1:
                            subject += f" and {len(movements) - 1} other item(s)"
                        body = (
                            "A stock addition was recorded in your viARMS account.\n\n"
                            "The attached workbook contains the stock-in details and added stock cost value."
                        )
                    email = EmailMessage(subject, body, None, [report.recipient])
                    email.attach(
                        f"viarms_inventory_{report.created_at:%Y%m%d_%H%M%S}_{report.pk}.xlsx",
                        attachment,
                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    )
                    accepted = email.send(fail_silently=False)
                    if accepted != 1:
                        raise RuntimeError('The configured email backend did not accept the message.')
                    report.status = 'SENT'
                    report.sent_at = timezone.now()
                    report.last_error = ''
                    sent += 1
                except Exception as exc:
                    report.last_error = str(exc)[:2000]
                    if report.attempts >= 5:
                        report.status = 'FAILED'
                        failed += 1
                    else:
                        report.next_attempt_at = timezone.now() + timedelta(
                            minutes=2 ** report.attempts
                        )
                report.save(update_fields=[
                    'attempts', 'status', 'sent_at', 'last_error', 'next_attempt_at'
                ])
        return sent, failed

    @staticmethod
    def _build_stock_workbook(report, movements):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter

        workbook = Workbook()
        sheet = workbook.active
        if report.include_inventory_snapshot:
            sheet.title = 'Inventory by Category'
            sheet.append(['Inventory snapshot created', timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S')])
            sheet.append([])
            sheet.append([
                'Category', 'Product', 'SKU', 'Batch', 'Shop', 'Last updated', 'Quantity',
                'Unit cost', 'Cost value', 'Unit selling price', 'Retail value',
            ])
            products = Product.objects.filter(is_active=True).select_related('category', 'shop')
            if report.tenant_owner_id:
                products = products.filter(shop__tenant_owner_id=report.tenant_owner_id)
            for product in products.order_by('category__name', 'name', 'shop__name').iterator():
                quantity = product.stock_quantity
                sheet.append([
                    product.category.name if product.category_id else 'Uncategorized',
                    product.name, product.sku, product.batch_number or '',
                    product.shop.name if product.shop_id else '',
                    timezone.localtime(product.updated_at).strftime('%Y-%m-%d %H:%M:%S'),
                    quantity, float(product.cost_price), float(product.cost_price * quantity),
                    float(product.selling_price), float(product.selling_price * quantity),
                ])
        else:
            sheet.title = 'Stock In'
            sheet.append(['Stock added', timezone.localtime(report.created_at).strftime('%Y-%m-%d %H:%M:%S')])
            sheet.append([])
            sheet.append([
                'Category', 'Product', 'SKU', 'Batch', 'Shop', 'Date added',
                'Quantity before', 'Quantity added', 'Quantity after', 'Unit cost', 'Added stock cost value',
            ])
            for movement in movements:
                sheet.append([
                    movement.category_name or 'Uncategorized', movement.product_name, movement.sku,
                    movement.batch_number, movement.shop_name,
                    timezone.localtime(movement.created_at).strftime('%Y-%m-%d %H:%M:%S'),
                    movement.quantity_before, movement.quantity_added, movement.quantity_after,
                    float(movement.unit_cost), float(movement.unit_cost * movement.quantity_added),
                ])

        sheet.freeze_panes = 'A4'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[3]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='315E81')
        for col_cells in sheet.columns:
            width = min(max(max(len(str(cell.value or '')) for cell in col_cells) + 2, 12), 34)
            sheet.column_dimensions[get_column_letter(col_cells[0].column)].width = width

        output = BytesIO()
        workbook.save(output)
        return output.getvalue()
