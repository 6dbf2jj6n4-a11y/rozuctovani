"""Male grafy po Tridach - kazda Trida vlastni graf s VLASTNIM meritkem.

V jednom spolecnem grafu teplo v zime pritisklo ostatni rady k ose.
Pouziva portal klienta (billing/graf_klienta.py) a Přehled v adminu
(core/dashboard.py). Geometrie SVG se pocita tady, sablona
(billing/_graf.html) jen kresli. Daniel 2026-12-30.
"""
import math
from decimal import Decimal

from core.models import InvoiceClassColor

SIRKA = 230
VYSKA_GRAFU = 96
OKRAJ_VLEVO = 52
OKRAJ_VPRAVO = 16
OKRAJ_NAHORE = 10
OKRAJ_DOLE = 22
MAX_POPISKU = 4
POCTY_MESICU = (6, 12, 24)


def pocet_mesicu(request):
    """Kolik mesicu ukazat (?n=) - 6, 12 nebo 24."""
    try:
        n = int(request.GET.get("n", 12))
    except ValueError:
        return 12
    return n if n in POCTY_MESICU else 12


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


def _cislo(hodnota):
    return f"{hodnota:,.0f}".replace(",", "\u00a0")


def _popis_obdobi(period):
    return f"{period.month}/{str(period.year)[2:]}"


def sestav_grafy(castky, obdobi, odkaz, vybrane=None):
    """Data pro sablonu billing/_graf.html, nebo None, kdyz neni co kreslit.

    castky  - {period.id: {kod tridy: Decimal, nebo None = nezapsano}};
              None se kresli jako mezera, ne jako nula
    obdobi  - obdobi CHRONOLOGICKY
    odkaz   - funkce (period, kod tridy) -> kam vede klik na mesic
    vybrane - zvyraznene obdobi; jinak posledni, ktere ma v grafu hodnotu
    """
    obdobi = list(obdobi)
    tridy = [
        (kod, nazev) for kod, nazev in InvoiceClassColor.choices()
        if any(castky[p.id].get(kod) for p in obdobi)
    ]
    if not obdobi or not tridy:
        return None

    pocet = len(obdobi)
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

    barvy = {c.invoice_class: c for c in InvoiceClassColor.objects.all()}
    grafy = []
    for kod, nazev in tridy:
        hodnoty = [castky[p.id].get(kod) for p in obdobi]
        y_max = _hezke_maximum(max(h for h in hodnoty if h is not None))

        def _y(hodnota):
            return float(zakladna - (hodnota / y_max) * VYSKA_GRAFU)

        body = [
            {
                "i": i, "x": _x(i), "y": None if h is None else _y(h), "obdobi": p,
                "castka": "nezapsáno" if h is None else f"{_cislo(h)} Kč",
                "odkaz": odkaz(p, kod),
                # Neviditelny sloupec pres celou vysku - do bodu by se spatne trefovalo.
                "zona_x": max(_x(i) - krok_x / 2, 0),
            }
            for i, (p, h) in enumerate(zip(obdobi, hodnoty))
        ]
        # Cara se v nezapsanem mesici prerusi; osamoceny mesic je jen tecka.
        useky, usek = [], []
        for b in body + [{"y": None}]:
            if b["y"] is not None:
                usek.append(b)
            elif usek:
                useky.append(usek)
                usek = []
        if vybrane in obdobi:
            aktivni = body[obdobi.index(vybrane)]
        else:
            aktivni = [b for b in body if b["y"] is not None][-1]
        barva = barvy.get(kod)
        grafy.append({
            "kod": kod, "nazev": nazev,
            "svetla": barva.text_color_light if barva else "#2563eb",
            "tmava": barva.text_color_dark if barva else "#60a5fa",
            "body": body,
            "aktivni": aktivni,
            "cary": [" ".join(f"{b['x']:.1f},{b['y']:.1f}" for b in u) for u in useky if len(u) > 1],
            "tecky": [u[0] for u in useky if len(u) == 1],
            "mrizka": [
                {"y": _y(h), "popis_y": _y(h) + 3.5, "popis": _cislo(h)}
                for h in (Decimal("0"), y_max / 2, y_max)
            ],
        })

    tabulka = []
    for p in reversed(obdobi):
        hodnoty = [castky[p.id].get(kod) for kod, _ in tridy]
        tabulka.append({
            "obdobi": p, "hodnoty": hodnoty,
            "celkem": sum((h for h in hodnoty if h is not None), Decimal("0")),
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
    }
