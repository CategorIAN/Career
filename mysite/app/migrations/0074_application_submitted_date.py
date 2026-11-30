from datetime import datetime, time

from django.db import migrations, models
from django.utils import timezone


def copy_submitted_dates(apps, schema_editor):
    """Copy each stored submission timestamp's configured-local calendar date."""
    Application = apps.get_model("app", "Application")
    for application in Application.objects.exclude(submitted__isnull=True).iterator():
        submitted = application.submitted
        if timezone.is_aware(submitted):
            submitted = timezone.localtime(submitted, timezone.get_current_timezone())
        application.submitted_date = submitted.date()
        application.save(update_fields=["submitted_date"])


def restore_submitted_datetimes(apps, schema_editor):
    """Restore dates as midnight datetimes in the configured project timezone."""
    Application = apps.get_model("app", "Application")
    for application in Application.objects.exclude(submitted_date__isnull=True).iterator():
        application.submitted = timezone.make_aware(
            datetime.combine(application.submitted_date, time.min),
            timezone.get_current_timezone(),
        )
        application.save(update_fields=["submitted"])


class Migration(migrations.Migration):
    dependencies = [("app", "0073_role_short_term")]

    operations = [
        migrations.AddField(
            model_name="application",
            name="submitted_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(copy_submitted_dates, restore_submitted_datetimes),
        migrations.RemoveField(
            model_name="application",
            name="submitted",
        ),
        migrations.RenameField(
            model_name="application",
            old_name="submitted_date",
            new_name="submitted",
        ),
    ]
