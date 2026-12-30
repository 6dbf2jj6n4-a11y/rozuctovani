"""Grafy vyuctovani klienta po Tridach - pro klientsky portal (Moje vyuctovani).

Obdoba admin sestavy "Grafy nákladů dle tříd" (core/admin.py), ale pro
jednoho klienta a jen s tim, co klient opravdu plati: BillingLine
is_billed=True (polozky v pausalu se mu zvlast neuctuji, stejne jako na
fakture a ve vyuctovani). Geometrie SVG se pocita tady, sablona
(billing/_graf.html) jen kresli. Daniel 2026-12-14.

Kazda Trida ma vlastni maly graf s VLASTNIM meritkem: v jednom spolecnem
grafu teplo v zime ostatni rady pritisklo k ose. Daniel 2026-12-30.
"""
import math
from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from core.models import BillingLine, InvoiceClassColor

SIRKA = 224
VYSKA_GRAFU = 96
OKRAJ_VLEVO = 46
OKRAJ_VPRAVO = 16
OKRAJ_NAHORE = 10
OKRAJ_DOLE = 22
MAX_POPISKU = 4


def _hezke_maximum(hodnota):
    """Zaokrouhli nahoru na hezke cislo pro osu Y. Kroky jsou jemne, at
    maly graf nema pulku vysky prazdnou; polovina maxima (prostredni linka)
    vychazi vzdy na cele koruny."""
    hodnota = float(hodnota)
    if hodnota <= 10:
        return Decimal("10")
    exp = math.floor(math.log10(hodnota))
    kroky = (1, 2, 4, 6, 8, 10) if exp < 2 else (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)
    zaklad = hodnota / (10 ** exp)
    hezke = next((k for k in kroky if zaklad <= k), 10)
    return Decimal(str(hezke)) * (Decimal("10") ** exp)


def _koruny(hodnota):
    return f"{hodnota:,.0f}".replace(",", "\u00a0")


def _popis_obdobi(period):
    return f"{period.month}/{str(period.year)[2:]}"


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


def sestav_graf(client, obdobi, vybrane=None):
    """`obdobi` = obdobi klienta CHRONOLOGICKY, `vybrane` = zvyraznene
    obdobi (jinak posledni). Vraci dict pro sablonu, nebo None, kdyz neni
    co kreslit."""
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

    pocet = len(obdobi)
    aktivni = obdobi.index(vybrane) if vybrane in obdobi else pocet - 1
    sirka_plochy = SIRKA - OKRAJ_VLEVO - OKRAJ_VPRAVO
    zakladna = OKRAJ_NAHORE + VYSKA_GRAFU
    krok_x = sirka_plochy / (pocet - 1) if pocet > 1 else sirka_plochy

    def _x(i):
        if pocet == 1:
            return OKRAJ_VLEVO + sirka_plochy / 2
        return OKRAJ_VLEVO + krok_x * i

    # Popisky mesicu od konce, at je posledni mesic popsany vzdy.
    krok_popisku = max(1, math.ceil(pocet / MAX_POPISKU))
    popisky = [
        {"x": _x(i), "text": _popis_obdobi(p)}
        for i, p in enumerate(obdobi) if (pocet - 1 - i) % krok_popisku == 0
    ]

    grafy = []
    for kod, nazev in tridy:
        hodnoty = [castky[p.id].get(kod, Decimal("0")) for p in obdobi]
        y_max = _hezke_maximum(max(hodnoty))

        def _y(hodnota):
            return float(zakladna - (hodnota / y_max) * VYSKA_GRAFU)

        body = [
            {
                "i": i, "x": _x(i), "y": _y(h), "obdobi": p, "castka": _koruny(h),
                # Neviditelny sloupec pres celou vysku - do bodu by se spatne trefovalo.
                "zona_x": max(_x(i) - krok_x / 2, 0),
            }
            for i, (p, h) in enumerate(zip(obdobi, hodnoty))
        ]
        barva = barvy.get(kod)
        grafy.append({
            "kod": kod, "nazev": nazev,
            "svetla": barva.text_color_light if barva else "#2563eb",
            "tmava": barva.text_color_dark if barva else "#60a5fa",
            "body": body,
            "aktivni": body[aktivni],
            "body_text": " ".join(f"{b['x']:.1f},{b['y']:.1f}" for b in body),
            "mrizka": [
                {"y": _y(h), "popis_y": _y(h) + 3.5, "popis": _koruny(h)}
                for h in (Decimal("0"), y_max / 2, y_max)
            ],
        })

    tabulka = []
    for p in reversed(obdobi):
        hodnoty = [castky[p.id].get(kod, Decimal("0")) for kod, _ in tridy]
        tabulka.append({
            "obdobi": p, "hodnoty": hodnoty, "celkem": sum(hodnoty, Decimal("0")),
            "vybrane": vybrane is not None and p == vybrane,
        })

    return {
        "sirka": SIRKA,
        "vyska": zakladna + OKRAJ_DOLE,
        "okraj_vlevo": OKRAJ_VLEVO,
        "popis_x": OKRAJ_VLEVO - 6,
        "konec_x": SIRKA - OKRAJ_VPRAVO,
        "nahore": OKRAJ_NAHORE,
        "zakladna": zakladna,
        "zona_sirka": krok_x,
        "grafy": grafy,
        "popisky": popisky,
        "tridy": [nazev for _, nazev in tridy],
        "tabulka": tabulka,
        # Detail otevreneho obdobi: v grafu neni, sablona to rekne.
        "vybrane_chybi": vybrane is not None and vybrane not in obdobi,
    }
