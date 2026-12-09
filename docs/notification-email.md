# Notification email delivery

Admin announcements and system events are saved in the in-app notification center. Emails are written to the database outbox in the same transaction, so an SMTP outage does not remove the in-app notification. Stock increases also create a durable stock movement record and queue an Excel report for the tenant admin. The stock report includes the added quantities and a categorized inventory snapshot with cost and retail values.

Stock-in workbooks contain only the stock additions in that operation. For a full snapshot, run `python manage.py email_inventory_backup` on demand or schedule it weekly; this queues one workbook per tenant admin for the regular email worker. Both workbooks are generated in memory; the app does not save report files to media or cloud file storage. The email provider may retain attachments in the recipient's mailbox.

After applying database migrations, run the email worker with:

```powershell
.\.venv\Scripts\python.exe manage.py send_notification_emails
```

Schedule that command to run every few minutes in the deployment environment. It also delivers queued web push notifications. For a one-time retry of messages that exhausted their automatic retries, run:

```powershell
.\.venv\Scripts\python.exe manage.py send_notification_emails --retry-failed
```

The worker retries transient failures up to five attempts and reports sent, pending, and failed counts. Set `EMAIL_TIMEOUT` in `.env` to control how long each SMTP attempt can block (defaults to 10 seconds). The command must run in the same environment and use the same database and SMTP environment variables as the Django app.

## Product expiry alerts

Schedule this command once per day to scan active, in-stock products belonging to a tenant:

```powershell
.\.venv\Scripts\python.exe manage.py send_product_expiry_alerts
```

Products with an expiry date within 30 days receive a one-time warning. On the expiry date, remaining stock receives a one-time expired-stock alert. Both alerts include the product, branch, SKU, batch, expiry date, remaining quantity, unit cost, and stock cost value. The value is calculated as `cost price × remaining stock`; it is an estimate and does not automatically remove or write off inventory. Alerts appear in the in-app notification center, and email and push deliveries are queued for all active users in the tenant. Users must enable push on each browser/device.

Real web push requires HTTPS and a VAPID key pair. Configure the unpadded URL-safe base64 public key in `VAPID_PUBLIC_KEY`, the matching unpadded URL-safe base64 PKCS#8 DER private key in `VAPID_PRIVATE_KEY`, and a contact address in `VAPID_SUBJECT` (for example, `mailto:admin@example.com`). Generate a pair with the installed `cryptography` package:

```python
from base64 import urlsafe_b64encode
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

key = ec.generate_private_key(ec.SECP256R1())
private_der = key.private_bytes(
    serialization.Encoding.DER,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
public_point = key.public_key().public_bytes(
    serialization.Encoding.X962,
    serialization.PublicFormat.UncompressedPoint,
)
encode = lambda value: urlsafe_b64encode(value).rstrip(b'=').decode('ascii')
print('VAPID_PUBLIC_KEY=' + encode(public_point))
print('VAPID_PRIVATE_KEY=' + encode(private_der))
```

Keep the private key only in the deployment environment or `.env`; never commit or share it. The daily scan queues notifications, and the regular `send_notification_emails` worker sends the emails and web pushes. `WEB_PUSH_TIMEOUT` controls the timeout for each push request and defaults to 10 seconds. Without VAPID keys, email and in-app alerts continue to work, while push deliveries remain pending.
