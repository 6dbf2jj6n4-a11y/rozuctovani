"""Napojeni na ucetnictvi po pronajimatelich + MyUcto (Daniel 2026-12-20).

Dosavadni jediny zaznam se priradi pronajimateli, ktery vlastni nejvic
arealu (v produkci CALAMARI SE - FM a NJ); system zustava ABRA Flexi."""
import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Count


def priradit(apps, schema_editor):
    Napojeni = apps.get_model("core", "NapojeniUcetnictvi")
    Client = apps.get_model("core", "Client")
    zaznam = Napojeni.objects.filter(pronajimatel__isnull=True).order_by("pk").first()
    if zaznam is None:
        return
    pronajimatel = (
        Client.objects.filter(is_landlord=True).annotate(n=Count("owned_sites"))
        .order_by("-n", "pk").first()
    )
    if pronajimatel is not None:
        zaznam.pronajimatel = pronajimatel
        zaznam.save(update_fields=["pronajimatel"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0125_servicepoolitem_cenik_prodejni"),
    ]

    operations = [
        migrations.AddField(
            model_name="napojeniucetnictvi",
            name="pronajimatel",
            field=models.OneToOneField(
                limit_choices_to={"is_landlord": True}, null=True,
                on_delete=django.db.models.deletion.PROTECT, related_name="napojeni_ucetnictvi",
                to="core.client", verbose_name="Pronajímatel",
            ),
        ),
        migrations.AddField(
            model_name="napojeniucetnictvi",
            name="myucto_url",
            field=models.URLField(
                blank=True, default="https://myucto.cz",
                help_text="Jen u vlastní instalace MyÚčta je potřeba změnit.",
                verbose_name="Adresa MyÚčta",
            ),
        ),
        migrations.AddField(
            model_name="napojeniucetnictvi",
            name="token_promenna",
            field=models.CharField(
                blank=True, default="MYUCTO_TOKEN", max_length=60,
                help_text=(
                    "Název proměnné na Railway, ve které je API token MyÚčta (Firma → API "
                    "tokeny, stačí oprávnění „čtení“). Token sám se sem nepíše."
                ),
                verbose_name="Proměnná s API tokenem",
            ),
        ),
        migrations.AlterField(
            model_name="napojeniucetnictvi",
            name="system",
            field=models.CharField(
                choices=[
                    ("abra_flexi", "ABRA Flexi"),
                    ("myucto", "MyÚčto (zatím jen čtení faktur)"),
                    ("rucne", "Žádný – faktury se nahrávají ručně"),
                ],
                default="abra_flexi", max_length=20, verbose_name="Účetní systém",
                help_text=(
                    "ABRA Flexi: porovnání faktur s vyúčtováním a u Období akce „Dotáhnout "
                    "podkladové faktury z ABRA“.\n"
                    "MyÚčto: zatím jen porovnání vydaných faktur; podkladové faktury se "
                    "nahrávají ručně v Nastavení → Podkladové faktury.\n"
                    "Ručně jde podkladovou fakturu přidat vždy, třeba pelety."
                ),
            ),
        ),
        migrations.RunPython(priradit, migrations.RunPython.noop),
    ]
