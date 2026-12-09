from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('rms', '0034_tenant_store_settings'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='sale_mode',
            field=models.CharField(choices=[('RETAIL', 'Retail only'), ('WHOLESALE', 'Wholesale only'), ('BOTH', 'Retail and wholesale')], default='RETAIL', max_length=20),
        ),
        migrations.AddField(
            model_name='product',
            name='wholesale_unit',
            field=models.CharField(choices=[('PIECE', 'Pieces'), ('PACK', 'Packs')], default='PIECE', max_length=20),
        ),
        migrations.AddField(
            model_name='product',
            name='wholesale_price',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='pack_size',
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='sale',
            name='sale_mode',
            field=models.CharField(choices=[('RETAIL', 'Retail'), ('WHOLESALE', 'Wholesale')], default='RETAIL', max_length=20),
        ),
        migrations.AddField(
            model_name='saleitem',
            name='units_quantity',
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='saleitem',
            name='wholesale_unit',
            field=models.CharField(choices=[('PIECE', 'Pieces'), ('PACK', 'Packs')], default='PIECE', max_length=20),
        ),
    ]
