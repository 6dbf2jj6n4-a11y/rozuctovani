"""
Klient pro verejne ARES REST API (ares.gov.cz) - zakladni udaje o firme
a vypis z verejneho rejstriku (soud/oddil/vlozka). Pouziva se serverove
(napr. v management prikazu doplnit_ares) - pro klientske pouziti v
adminu viz core/static/core/js/ares_lookup.js, ktery dela totez primo
z prohlizece (tam CORS ARES povoluje, na rozdil od Registru DPH).
"""
import json
import re
import urllib.error
import urllib.request

BASIC_URL = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty/{ico}"
VR_URL = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty-vr/{ico}"
RZP_URL = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty-rzp/{ico}"

# pravniForma "101" = fyzicka osoba podnikajici dle zivnostenskeho zakona
# (OSVC) - ta neni v obchodnim rejstriku (VR), ale v zivnostenskem (RZP).
PRAVNI_FORMA_OSVC = "101"

# ARES vraci soud jen jako zkratku (napr. "KSOS") - obchodni rejstrik v CR
# vede jen techto 8 soudu, mapa je tedy uzavrena a stabilni.
COURT_NAMES = {
    "MSPH": "Městský soud v Praze",
    "KSPH": "Krajský soud v Praze",
    "KSCB": "Krajský soud v Českých Budějovicích",
    "KSPL": "Krajský soud v Plzni",
    "KSUL": "Krajský soud v Ústí nad Labem",
    "KSHK": "Krajský soud v Hradci Králové",
    "KSBR": "Krajský soud v Brně",
    "KSOS": "Krajský soud v Ostravě",
}


def _get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None


# Prvni cast textove adresy: "Vitkovicka 3335/15", "Liskovec 393", "c.p. 256".
_TEXT_ULICE = re.compile(r"^(?P<ulice>.+?)\s+(?P<cislo>\d+[A-Za-z]?(?:/\d+[A-Za-z]?)?)$")


def ulice_a_cislo(sidlo):
    """(ulice, cislo) ze sidla v ARES. Stejne pravidlo je v ares_lookup.js.

    ARES (API 1.3) u casti adres nevyplni nazevUlice ani cisloOrientacni,
    prestoze je ulice v textovaAdresa (GEHER: "Vitkovicka 3335/15, ...").
    Pak se ulice a cislo vezmou z prvni casti textove adresy. Obec bez ulic
    ma v textu cast obce ("Liskovec 393"), nebo jen "c.p. 256" - tam se
    jako ulice pouzije cast obce, pripadne obec.
    """
    ulice = sidlo.get("nazevUlice") or ""
    cislo = str(sidlo.get("cisloDomovni") or "")
    orientacni = f"{sidlo.get('cisloOrientacni') or ''}{sidlo.get('cisloOrientacniPismeno') or ''}"
    if orientacni:
        cislo = f"{cislo}/{orientacni}"
    if ulice:
        return ulice, cislo

    m = _TEXT_ULICE.match((sidlo.get("textovaAdresa") or "").split(",")[0].strip())
    if m:
        ulice = m.group("ulice")
        if ulice.lower().startswith("č.") or ulice.lower().startswith("c."):  # č.p. / č.ev.
            ulice = ""
        cislo = m.group("cislo")
    return ulice or sidlo.get("nazevCastiObce") or sidlo.get("nazevObce") or "", cislo


def lookup_company(ico):
    """Vrati dict {name, dic, street, street_number, zip_code, city,
    insolvence_stav} nebo None.

    insolvence_stav je primo prevzaty priznak z ARES
    (seznamRegistraci.stavZdrojeIr - "Ir" = Insolvencni rejstrik):
    "AKTIVNI" (aktivni insolvencni rizeni), "HISTORICKY" (drive melo,
    uz uzavreno), "NEEXISTUJICI" (nikdy) nebo None (nezname). Oficialni
    verejna webova sluzba insolvencniho rejstriku (isir.justice.cz) je
    jen log/replikacni mechanismus (cely historicky zurnal udalosti k
    prehrani), ne jednoduchy dotaz podle ICO - tohle pole v ARES je
    nejjednodussi spolehlivy zdroj stejne informace, overeno na realnem
    pripadu (OKD, a.s., ICO 26863154 -> "AKTIVNI").
    """
    data = _get_json(BASIC_URL.format(ico=ico))
    if not data:
        return None
    result = {
        "name": data.get("obchodniJmeno") or "",
        "dic": data.get("dic") or "",
        "insolvence_stav": (data.get("seznamRegistraci") or {}).get("stavZdrojeIr"),
        "pravni_forma": data.get("pravniForma") or "",
        # Registrace k DPH: stavZdrojeDph "AKTIVNI" = platce, "NEEXISTUJICI"
        # / "HISTORICKY" = neni (uz neni), None = nezname. Clen skupiny DPH
        # ma vlastni DIC prazdne a skupinove v dicSkDph. Daniel 2026-12-19.
        "dph_stav": (data.get("seznamRegistraci") or {}).get("stavZdrojeDph"),
        "dic_skupina": data.get("dicSkDph") or "",
    }
    sidlo = data.get("sidlo") or {}
    result["street"], result["street_number"] = ulice_a_cislo(sidlo)
    psc = sidlo.get("psc")
    result["zip_code"] = str(psc) if psc else ""
    result["city"] = obec(sidlo)
    return result


def obec(sidlo):
    """Obec v postovnim tvaru z textove adresy ("..., 10100 Praha 10").
    nazevObce je u Prahy jen "Praha", klienti maji "Praha 10". Stejne
    pravidlo je v ares_lookup.js. Daniel 2026-11-10."""
    m = re.search(r"\b\d{3}\s?\d{2}\s+([^,]+)$", sidlo.get("textovaAdresa") or "")
    return m.group(1).strip() if m else (sidlo.get("nazevObce") or "")


def platna_spisova_znacka(data):
    """Platna spisova znacka z odpovedi VR. ARES vraci celou historii
    vcetne vymazanych - u GEHER GEO je PRVNI znacka KSBR vymazana 2020,
    platna je KSOS. Platna je ta bez datumVymazu; brala se drive prvni,
    takze by u firem po presunu dosadila stary soud. Stejne pravidlo je
    v ares_lookup.js. Daniel 2026-11-10."""
    zaznamy = (data or {}).get("zaznamy") or []
    zaznam = next((z for z in zaznamy if z.get("primarniZaznam")), zaznamy[0] if zaznamy else None)
    if not zaznam:
        return None
    platne = [sz for sz in (zaznam.get("spisovaZnacka") or []) if not sz.get("datumVymazu")]
    return platne[-1] if platne else None


def lookup_registry(ico):
    """Vrati dict {court, section, insert} (court uz rozepsany na plny nazev) nebo None."""
    data = _get_json(VR_URL.format(ico=ico))
    if not data:
        return None
    sz = platna_spisova_znacka(data)
    if not sz:
        return None
    soud_code = sz.get("soud")
    vlozka = sz.get("vlozka")
    return {
        "court": COURT_NAMES.get(soud_code, soud_code or ""),
        "section": sz.get("oddil") or "",
        "insert": str(vlozka) if vlozka else "",
    }


def lookup_trade_register(ico):
    """Vrati dict {zivnosti_aktivni, zivnosti_zanikle, provozovny_aktivni,
    provozovny_zanikle, obory} nebo None - protejsek k lookup_registry(),
    ale pro zivnostensky rejstrik (RZP), kde jsou fyzicke osoby (OSVC),
    ktere v obchodnim rejstriku (VR) vubec nejsou.

    Cistě informativni signal (napr. 0 aktivnich provozoven) - NENI to
    samo o sobe rizikovy priznak jako "v likvidaci"/insolvence, spousta
    OSVC legitimne podnika bez registrovane provozovny.
    """
    data = _get_json(RZP_URL.format(ico=ico))
    if not data:
        return None
    zaznamy = data.get("zaznamy") or []
    if not zaznamy:
        return None
    z = zaznamy[0]
    zivnosti_stav = z.get("zivnostiStav") or {}
    provozovny_stav = z.get("provozovnyStav") or {}
    aktivni_obory = [
        zivnost.get("predmetPodnikani")
        for zivnost in (z.get("zivnosti") or [])
        if not zivnost.get("datumZaniku") and zivnost.get("predmetPodnikani")
    ]
    return {
        "zivnosti_aktivni": zivnosti_stav.get("pocetAktivnich"),
        "zivnosti_zanikle": zivnosti_stav.get("pocetZaniklych"),
        "provozovny_aktivni": provozovny_stav.get("pocetAktivnich"),
        "provozovny_zanikle": provozovny_stav.get("pocetZaniklych"),
        "obory": aktivni_obory,
    }
