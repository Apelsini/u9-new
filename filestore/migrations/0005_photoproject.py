import uuid

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

STATUS_CHOICES = [
    ('idle', 'Not started'),
    ('queued', 'Queued'),
    ('running', 'Processing'),
    ('done', 'Done'),
    ('failed', 'Failed'),
]


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('filestore', '0004_torrentjob_expires_at'),
    ]

    operations = [
        migrations.CreateModel(
            name='PhotoProject',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('work_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('original_name', models.CharField(max_length=255)),
                ('original_ext', models.CharField(max_length=8)),
                ('width', models.PositiveIntegerField(default=0)),
                ('height', models.PositiveIntegerField(default=0)),
                ('original_bytes', models.PositiveBigIntegerField(default=0)),
                ('created_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ('expires_at', models.DateTimeField(db_index=True)),
                ('preview_status', models.CharField(choices=STATUS_CHOICES, db_index=True, default='idle', max_length=8)),
                ('preview_settings', models.JSONField(blank=True, default=dict)),
                ('preview_request', models.PositiveIntegerField(default=0)),
                ('preview_progress', models.FloatField(default=0)),
                ('preview_error', models.CharField(blank=True, max_length=500)),
                ('preview_requested_at', models.DateTimeField(blank=True, null=True)),
                ('preview_finished_at', models.DateTimeField(blank=True, null=True)),
                ('preview_notes', models.CharField(blank=True, max_length=500)),
                ('full_status', models.CharField(choices=STATUS_CHOICES, db_index=True, default='idle', max_length=8)),
                ('full_settings', models.JSONField(blank=True, default=dict)),
                ('full_request', models.PositiveIntegerField(default=0)),
                ('full_progress', models.FloatField(default=0)),
                ('full_error', models.CharField(blank=True, max_length=500)),
                ('full_requested_at', models.DateTimeField(blank=True, null=True)),
                ('full_finished_at', models.DateTimeField(blank=True, null=True)),
                ('full_notes', models.CharField(blank=True, max_length=500)),
                ('full_width', models.PositiveIntegerField(default=0)),
                ('full_height', models.PositiveIntegerField(default=0)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='photo_projects', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
    ]
