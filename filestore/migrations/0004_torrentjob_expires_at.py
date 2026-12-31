from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('filestore', '0003_torrentjob_timing'),
    ]

    operations = [
        migrations.AddField(
            model_name='torrentjob',
            name='expires_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]
