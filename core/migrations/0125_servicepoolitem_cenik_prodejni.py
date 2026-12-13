"""ServicePoolItem.cenik_prodejni - u srazkovych vod je Cenik prodejni cena
za m2 plochy (55 Kc/m2/rok NJ, 50 FM), ne nakladova cena za m3 vody
(62,48). Engine pak Cenik na Naklad nepouzije. Daniel 2026-12-13.
Psano rucne - makemigrations v tomhle repu nabaluje cizi zmeny."""
from django.db import migrations, models


def zapnout_srazkove_vody(apps, schema_editor):
    ServicePoolItem = apps.get_model("core", "ServicePoolItem")
    ServicePoolItem.objects.filter(name__istartswith="srážkové vody").update(cenik_prodejni=True)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0124_unit_vyrazeno_od"),
    ]

    operations = [
        migrations.AddField(
            model_name="servicepoolitem",
            name="cenik_prodejni",
            field=models.BooleanField(
                default=False, verbose_name="Ceník = prodejní cena za m²",
                help_text=(
                    "Zapni u položek, kde Ceník neříká, kolik stojí jednotka nákladu, ale "
                    "kolik účtujeme klientům za m² plochy (srážkové vody: náklad 62,48 Kč/m³ "
                    "vody, klientům 55 Kč/m²/rok). Cena z Ceníku se pak na Náklad nikdy "
                    "nepoužije - cena za jednotku nákladu se zadává přímo na Nákladu "
                    "a předvyplní se z minulého měsíce."
                ),
            ),
        ),
        migrations.RunPython(zapnout_srazkove_vody, migrations.RunPython.noop),
    ]
