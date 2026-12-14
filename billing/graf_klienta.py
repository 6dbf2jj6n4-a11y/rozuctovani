"""Graf vyuctovani klienta po Tridach - pro klientsky portal (Moje vyuctovani).

Obdoba admin sestavy "Grafy nákladů dle tříd" (core/admin.py), ale pro
jednoho klienta a jen s tim, co klient opravdu plati: BillingLine
is_billed=True (polozky v pausalu se mu zvlast neuctuji, stejne jako na
fakture a ve vyuctovani). Geometrie SVG se pocita tady, sablona jen kresli.
Daniel 2026-12-14.
"""
import math
from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from core.models import BillingLine, InvoiceClassColor

SIRKA = 600
VYSKA_GRAFU = 220
OKRAJ_VLEVO = 64
OKRAJ_VPRAVO = 16
OKRAJ_NAHORE = 16
OKRAJ_DOLE = 30


def _hezke_maximum(hodnota):
    """Zaokrouhli nahoru na 1/2/5 x 10^n - pro osu Y."""
    hodnota = float(hodnota)
    if hodnota <= 0:
        return Decimal("100")
    exp = math.floor(math.log10(hodnota))
    zaklad = hodnota / (10 ** exp)
    hezke = 1 if zaklad <= 1 else 2 if zaklad <= 2 else 5 if zaklad <= 5 else 10
    return Decimal(str(hezke)) * (Decimal("10") ** exp)


def _popis_obdobi(period):
    return f"{period.month}/{str(period.year)[2:]}"


def sestav_graf(client, obdobi):
    """`obdobi` = obdobi klienta CHRONOLOGICKY. Vraci dict pro sablonu,
    nebo None, kdyz neni co kreslit."""
    obdobi = list(obdobi)
    if not obdobi:
        return None

    castky = defaultdict(lambda: defaultdict(Decimal))
    for radek in (
        BillingLine.objects.filter(
            client_card__client=client, is_billed=True, period__in=obdobi,
        ).values("period_id", "service_item__invoice_class").annotate(s=Sum("amount"))
    ):
        castky[radek["period_id"]][radek["service_item__invoice_class"]] += radek["s"] or Decimal("0")

    barvy = {c.invoice_class: c for c in InvoiceClassColor.objects.all()}
    tridy = [
        (kod, nazev) for kod, nazev in InvoiceClassColor.choices()
        if any(castky[p.id].get(kod) for p in obdobi)
    ]
    if not tridy:
        return None

    maximum = max(castky[p.id].get(kod, Decimal("0")) for p in obdobi for kod, _ in tridy)
    y_max = _hezke_maximum(maximum)
    sirka_plochy = SIRKA - OKRAJ_VLEVO - OKRAJ_VPRAVO
    zakladna = OKRAJ_NAHORE + VYSKA_GRAFU

    def _y(hodnota):
        return float(zakladna - (hodnota / y_max) * VYSKA_GRAFU)

    def _x(i):
        if len(obdobi) == 1:
            return OKRAJ_VLEVO + sirka_plochy / 2
        return OKRAJ_VLEVO + sirka_plochy * i / (len(obdobi) - 1)

    mrizka = []
    for i in range(5):
        hodnota = y_max * Decimal(i) / Decimal(4)
        y = _y(hodnota)
        mrizka.append({"y": y, "popis_y": y + 4, "popis": f"{hodnota:,.0f}".replace(",", " ")})

    # U hodne obdobi by se popisky prekryvaly - ukazat jen kazdy n-ty.
    krok_popisku = max(1, math.ceil(len(obdobi) / 12))

    rady = []
    for kod, nazev in tridy:
        body = [
            {"x": _x(i), "y": _y(castky[p.id].get(kod, Decimal("0"))),
             "hodnota": castky[p.id].get(kod, Decimal("0")), "obdobi": str(p)}
            for i, p in enumerate(obdobi)
        ]
        barva = barvy.get(kod)
        rady.append({
            "kod": kod, "nazev": nazev,
            "svetla": barva.text_color_light if barva else "#2563eb",
            "tmava": barva.text_color_dark if barva else "#60a5fa",
            "body": body,
            "body_text": " ".join(f"{b['x']:.1f},{b['y']:.1f}" for b in body),
        })

    tabulka = []
    for p in reversed(obdobi):
        hodnoty = [castky[p.id].get(kod, Decimal("0")) for kod, _ in tridy]
        tabulka.append({"obdobi": p, "hodnoty": hodnoty, "celkem": sum(hodnoty, Decimal("0"))})

    return {
        "sirka": SIRKA,
        "vyska": zakladna + OKRAJ_DOLE,
        "okraj_vlevo": OKRAJ_VLEVO,
        "zakladna": zakladna,
        "mrizka": mrizka,
        "rady": rady,
        "popisky": [
            {"x": _x(i), "text": _popis_obdobi(p)}
            for i, p in enumerate(obdobi) if i % krok_popisku == 0 or i == len(obdobi) - 1
        ],
        "tridy": [nazev for _, nazev in tridy],
        "tabulka": tabulka,
    }
