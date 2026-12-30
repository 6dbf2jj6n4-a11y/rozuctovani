"""Grafy vyuctovani klienta po Tridach - pro klientsky portal (Moje vyuctovani).

Jen to, co klient opravdu plati: BillingLine is_billed=True (polozky v
pausalu se mu zvlast neuctuji, stejne jako na fakture a ve vyuctovani).
Kresleni a meritka viz core/grafy_trid.py. Daniel 2026-12-14.
"""
from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from core.grafy_trid import sestav_grafy
from core.models import BillingLine, InvoiceClassColor


def vyber_obdobi(uzavrena, n, vybrane=None):
    """Poslednich `n` uzavrenych obdobi, CHRONOLOGICKY. `uzavrena` je od
    nejnovejsiho. Kdyz je `vybrane` starsi, okno se posune k nemu - at je
    v grafu vzdy videt mesic, na ktery se klient prave diva."""
    uzavrena = list(uzavrena)
    od = 0
    if vybrane is not None and vybrane in uzavrena and uzavrena.index(vybrane) >= n:
        # U nejstarsich mesicu okno doplnit novejsimi, at jich je porad n.
        od = min(uzavrena.index(vybrane), len(uzavrena) - n)
    return list(reversed(uzavrena[od:od + n]))


def sestav_graf(client, obdobi, odkaz, vybrane=None):
    """`obdobi` = obdobi klienta CHRONOLOGICKY, `vybrane` = zvyraznene
    obdobi (jinak posledni), `odkaz` viz core.grafy_trid.sestav_grafy."""
    obdobi = list(obdobi)
    castky = defaultdict(lambda: defaultdict(Decimal))
    for radek in (
        BillingLine.objects.filter(
            client_card__client=client, is_billed=True, period__in=obdobi,
        ).values("period_id", "service_item__invoice_class").annotate(s=Sum("amount"))
    ):
        castky[radek["period_id"]][radek["service_item__invoice_class"]] += radek["s"] or Decimal("0")

    kody = [kod for kod, _ in InvoiceClassColor.choices()]
    # Mesic bez radku = klient nic neplatil, tedy nula (ne "nezapsano").
    graf = sestav_grafy(
        {p.id: {kod: castky[p.id].get(kod, Decimal("0")) for kod in kody} for p in obdobi},
        obdobi, odkaz, vybrane,
    )
    if graf is None:
        return None
    graf["nadpis"] = "Vyúčtování podle druhu služby"
    graf["poznamka"] = (
        "Každý graf má vlastní měřítko. Částky v Kč bez DPH, jen uzavřená období a položky "
        "účtované zvlášť (služby v paušálu jsou v něm už zahrnuté)."
    )
    if vybrane is not None and vybrane not in obdobi:
        # Detail otevreneho obdobi: v grafu neni.
        graf["poznamka"] += " Vybrané období ještě není uzavřené, proto v grafech není."
    return graf
