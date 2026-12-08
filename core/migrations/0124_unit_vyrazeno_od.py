"""Unit.vyrazeno_od - prostor, ktery se uz nepronajima, se prestane
hlasit jako plocha bez karty (Plechovy sklad NJ). Daniel 2026-12-08.
Psano rucne - makemigrations v tomhle repu nabaluje cizi zmeny."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0123_trida_kladne_ztraty"),
    ]

    operations = [
        migrations.AddField(
            model_name="unit",
            name="vyrazeno_od",
            field=models.DateField(
                blank=True, null=True, verbose_name="Vyřazeno od",
                help_text=(
                    "Prostor se od tohoto dne už nepronajímá (zrušený, spojený s jiným, "
                    "nepoužívaný). Od toho dne se přestane hlásit jako plocha bez karty "
                    "– ve výpočtu, v sestavě i na Přehledu. Dřívější období zůstanou, "
                    "jak byla. Prázdné = prostor se pronajímá."
                ),
            ),
        ),
    ]
