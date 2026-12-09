"""Helpers for creating durable in-app notifications and queued email."""

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q

from .models import AdminNotification, NotificationEmail, NotificationPushDelivery


def get_notification_tenant(user):
    profile = getattr(user, 'profile', None)
    if profile:
        if profile.tenant_owner_id:
            return profile.tenant_owner
        if profile.shop_id and profile.shop.tenant_owner_id:
            return profile.shop.tenant_owner
    return user


@transaction.atomic
def create_admin_notification(*, title, message, notification_type='INFO',
                              target_tenant=None, sender=None, email_all_tenant_users=False):
    """Save a notification and queue its email and push deliveries."""
    notification = AdminNotification.objects.create(
        title=title,
        message=message,
        notification_type=notification_type,
        target_tenant=target_tenant,
        sender=sender,
    )

    if target_tenant:
        tenant_users = User.objects.filter(is_active=True, is_superuser=False).filter(
            Q(pk=target_tenant.pk)
            | Q(profile__tenant_owner=target_tenant)
            | Q(profile__shop__tenant_owner=target_tenant)
        ).distinct()
        push_recipients = tenant_users
        email_recipients = (
            tenant_users if email_all_tenant_users
            else User.objects.filter(pk=target_tenant.pk, is_active=True)
        )
    else:
        push_recipients = User.objects.filter(is_active=True, is_superuser=False)
        email_recipients = push_recipients.filter(profile__tenant_owner__isnull=True)

    NotificationPushDelivery.objects.bulk_create([
        NotificationPushDelivery(notification=notification, user=user)
        for user in push_recipients
    ])

    emails = set(email_recipients.exclude(email='').values_list('email', flat=True))
    subject = f"viARMS: {title}"
    email_body = (
        f"{title}\n\n{message}\n\n"
        "You can view this announcement in the Notifications area of your viARMS account."
    )
    NotificationEmail.objects.bulk_create([
        NotificationEmail(
            notification=notification,
            recipient=email,
            subject=subject,
            message=email_body,
        )
        for email in emails
    ])
    return notification
