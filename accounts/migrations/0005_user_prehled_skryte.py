"""Skryte boxy Prehledu pro kazdeho uzivatele - viz User.prehled_skryte.
Daniel 2026-12-08."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0004_user_photo"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="prehled_skryte",
            field=models.JSONField(blank=True, default=list, verbose_name="Skryté boxy Přehledu"),
        ),
    ]
