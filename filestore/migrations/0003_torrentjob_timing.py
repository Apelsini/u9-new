from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('filestore', '0002_torrentjob'),
    ]

    operations = [
        migrations.AddField(
            model_name='torrentjob',
            name='finished_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='torrentjob',
            name='download_rate',
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
