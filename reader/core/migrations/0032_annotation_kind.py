# Generated manually for 全文笔记（digest）

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0031_triagequeue'),
    ]

    operations = [
        migrations.AddField(
            model_name='annotation',
            name='kind',
            field=models.CharField(
                choices=[('annotation', '批注'), ('digest', '全文笔记')],
                db_index=True,
                default='annotation',
                max_length=16,
            ),
        ),
        migrations.AddConstraint(
            model_name='annotation',
            constraint=models.UniqueConstraint(
                condition=models.Q(('deleted_at__isnull', True), ('kind', 'digest')),
                fields=('source_type', 'source_id'),
                name='uniq_annotation_digest_live',
            ),
        ),
    ]
