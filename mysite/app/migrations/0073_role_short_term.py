from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("app", "0072_populate_optimization_lab_site_map")]

    operations = [
        migrations.AddField(
            model_name="role",
            name="short_term",
            field=models.BooleanField(default=False),
        ),
    ]
