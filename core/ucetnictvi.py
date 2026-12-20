"""Spolecne rozhrani k ucetnim systemum (ABRA Flexi, MyUcto) - zatim jen
CTENI vydanych faktur pro porovnani s vyuctovanim (porovnat_energie_flexi,
porovnat_najem_flexi). Vystavovani faktur prijde pozdeji. Daniel 2026-12-20.

Ktery system pouzit, urcuje NapojeniUcetnictvi pronajimatele:

    system = pro_pronajimatele(site.landlord)
    for faktura in system.vydane_faktury("energie 11/2026", stredisko="NJ", s_polozkami=True):
        faktura.partner, faktura.zaklad, [p.kod for p in faktura.polozky]

Obe implementace vraci stejne datove tridy (Faktura, Polozka), prikazy uz
nevi, odkud data jsou.

ABRA Flexi: faktury se poznaji podle hlavickoveho popisu ("energie
MM/RRRR", "nájem MM/RRRR"), stredisko je kod strediska, kod polozky je
ELEKTRO/VODA/TEPLO/OSTATNI. Chovani je presne to, co mely prikazy pred
prevodem (overeno porovnanim vystupu za 11/2026).

MyUcto (REST /api/v1, Bearer token): hlavickovy popis nema - faktura se
hleda fulltextem (`q`, prohledava i popisy polozek) a pak se overi, ze
popis je v poznamce nad polozkami nebo v textu nektere polozky. Stredisko
= stitek dimenze (dimension_labels) nebo nazev zakazky. Kod polozky =
kod polozky prodavajiciho, jinak prvni slovo textu. TOHLE JE ODHAD podle
dokumentace (myucto.cz/api/openapi.yaml) - overit na skutecnych datech,
az bude token.
"""
import os
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal

import requests


class UcetniSystemError(Exception):
    """Ucetni system neodpovida, chybi pristupove udaje, spatny token..."""


@dataclass
class Polozka:
    kod: str            # ELEKTRO / VODA / TEPLO / OSTATNI / "" (zaokrouhleni)
    nazev: str
    zaklad: Decimal     # bez DPH


@dataclass
class Faktura:
    id: str
    cislo: str
    partner: str
    ico: str
    popis: str
    stredisko: str
    zaklad: Decimal     # bez DPH
    celkem: Decimal     # s DPH
    polozky: list = field(default_factory=list)


def _dec(value):
    try:
        return Decimal(str(value)) if value is not None else Decimal("0")
    except (TypeError, ValueError, ArithmeticError):
        return Decimal("0")


def _bez_diakritiky(text):
    rozlozeny = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in rozlozeny if not unicodedata.combining(c))


class UcetniSystem:
    nazev = ""
    zkratka = ""  # do hlavicek tabulek ("Flexi bez DPH")
    v_systemu = ""  # "chybí ve Flexi"

    def vydane_faktury(self, popis, stredisko=None, s_polozkami=False):
        raise NotImplementedError

    def over_spojeni(self):
        """Jeden maly dotaz; vrati popis spojeni (firma/uzivatel), jinak
        UcetniSystemError."""
        raise NotImplementedError


class FlexiSystem(UcetniSystem):
    nazev = "ABRA Flexi"
    zkratka = "Flexi"
    v_systemu = "ve Flexi"
    PROMENNE = ("FLEXI_URL", "FLEXI_COMPANY", "FLEXI_USER", "FLEXI_PASS")

    def __init__(self, client=None):
        self._client = client

    @property
    def client(self):
        if self._client is None:
            from core.flexi_client import FlexiClient

            chybi = [k for k in self.PROMENNE if not os.environ.get(k)]
            if chybi:
                raise UcetniSystemError("Na serveru chybí proměnné: " + ", ".join(chybi))
            self._client = FlexiClient()
        return self._client

    def _volat(self, fn, *args, **kwargs):
        from core.flexi_client import FlexiAPIError

        try:
            return fn(*args, **kwargs)
        except FlexiAPIError as e:
            raise UcetniSystemError(f"Flexi API chyba {e.status_code}: {e.response_body}") from e
        except requests.RequestException as e:
            raise UcetniSystemError(f"ABRA neodpovídá: {e}") from e

    def vydane_faktury(self, popis, stredisko=None, s_polozkami=False):
        filtr = f"popis = '{popis}'"
        if stredisko:
            filtr += f" and stredisko = 'code:{stredisko}'"
        zaznamy = self._volat(
            self.client.list_records, "faktura-vydana",
            filter_expr=filtr, extra_params={"limit": 0, "detail": "full"},
        )
        faktury = []
        for inv in zaznamy:
            faktura = Faktura(
                id=str(inv.get("id")),
                cislo=inv.get("kod") or "",
                partner=inv.get("nazFirmy") or (inv.get("firma@showAs") or "").split(":", 1)[-1].strip(),
                ico=inv.get("ic") or "",
                popis=inv.get("popis") or "",
                stredisko=(inv.get("stredisko") or "").replace("code:", "").strip(),
                zaklad=_dec(inv.get("sumZklCelkem")),
                celkem=_dec(inv.get("sumCelkem")),
                polozky=None,
            )
            if s_polozkami:
                faktura.polozky = self._polozky(inv["id"])
            faktury.append(faktura)
        return faktury

    def _polozky(self, faktura_id):
        """Polozky zvlastnim dotazem s detail=full - u polozek je zaklad
        v sumZkl (sumZklCelkem tam ve Flexi neexistuje, viz
        porovnat_energie_flexi). Chyba u jedne faktury = None, prikaz ji
        jen ohlasi."""
        from core.flexi_client import FlexiAPIError

        url = self.client._evidence_url(f"faktura-vydana/{faktura_id}/faktura-vydana-polozka")
        try:
            data = self.client._request("GET", url, params={"detail": "full"})
        except FlexiAPIError:
            return None
        return [
            Polozka(kod=(p.get("kod") or "").strip(), nazev=p.get("nazev") or "", zaklad=_dec(p.get("sumZkl")))
            for p in (data or {}).get("winstrom", {}).get("faktura-vydana-polozka", [])
        ]

    def over_spojeni(self):
        self._volat(self.client.list_records, "faktura-prijata", extra_params={"limit": "1"})
        return f"{os.environ['FLEXI_URL']} / firma {os.environ['FLEXI_COMPANY']} / uživatel {os.environ['FLEXI_USER']}"


class MyUctoSystem(UcetniSystem):
    nazev = "MyÚčto"
    zkratka = "MyÚčto"
    v_systemu = "v MyÚčtu"
    # Jen vystavene doklady - koncepty a storna se nefakturovaly.
    STAVY = "issued,sent,reminded,paid"
    TYPY = "invoice,credit_note,tax_document"
    ZNAME_KODY = ("ELEKTRO", "VODA", "TEPLO", "OSTATNI")

    def __init__(self, url="https://myucto.cz", token_promenna="MYUCTO_TOKEN", token=None, session=None):
        self.url = (url or "https://myucto.cz").rstrip("/")
        self.token_promenna = token_promenna or "MYUCTO_TOKEN"
        self._token = token
        self.session = session or requests.Session()

    @property
    def token(self):
        token = self._token or os.environ.get(self.token_promenna)
        if not token:
            raise UcetniSystemError(f"Na serveru chybí proměnná {self.token_promenna} s API tokenem MyÚčta.")
        return token

    def _get(self, cesta, params=None):
        try:
            resp = self.session.get(
                f"{self.url}/api/v1/{cesta}", params=params, timeout=30,
                headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
            )
        except requests.RequestException as e:
            raise UcetniSystemError(f"MyÚčto neodpovídá: {e}") from e
        if resp.status_code >= 400:
            try:
                chyba = resp.json().get("error") or {}
                text = f"{chyba.get('code', '')}: {chyba.get('message', '')}".strip(": ")
            except ValueError:
                text = resp.text[:200]
            raise UcetniSystemError(f"MyÚčto API chyba {resp.status_code}: {text}")
        return resp.json()

    def _seznam(self, params):
        """Vsechny stranky GET /invoices; data jsou mesicni skupiny."""
        vysledek, stranka = [], 1
        while True:
            data = self._get("invoices", {**params, "page": stranka, "per_page": 200})
            for skupina in data.get("data") or []:
                vysledek.extend(skupina.get("invoices") or [])
            meta = data.get("meta") or {}
            if stranka >= int(meta.get("pages") or 1):
                return vysledek
            stranka += 1

    def _kod(self, polozka):
        kod = (polozka.get("seller_item_code") or "").strip().upper()
        if kod:
            return kod
        slova = _bez_diakritiky(polozka.get("description") or "").upper().split()
        return slova[0] if slova and slova[0] in self.ZNAME_KODY else ""

    def vydane_faktury(self, popis, stredisko=None, s_polozkami=False):
        hledany = _bez_diakritiky(popis).lower()
        zaznamy = self._seznam({
            "q": popis, "filter[status]": self.STAVY, "filter[type]": self.TYPY,
            "filter[include_dimensions]": 1,
        })
        faktury = []
        for inv in zaznamy:
            stitky = [s.strip() for s in inv.get("dimension_labels") or []]
            stred = next((s for s in stitky if stredisko and s.upper() == stredisko.upper()), "")
            stred = stred or inv.get("project_name") or (stitky[0] if stitky else "")
            if stredisko and stred.upper() != stredisko.upper():
                continue
            detail = None
            poznamka = _bez_diakritiky(inv.get("note_above_items") or "").lower()
            if hledany not in poznamka:
                # Popis nemusi byt v hlavicce - overi se v textech polozek.
                detail = self._get(f"invoices/{inv['id']}")
                texty = [_bez_diakritiky(p.get("description") or "").lower() for p in detail.get("items") or []]
                if not any(hledany in t for t in texty) and hledany not in _bez_diakritiky(
                        detail.get("note_above_items") or "").lower():
                    continue
            faktura = Faktura(
                id=str(inv["id"]),
                cislo=inv.get("varsymbol") or "",
                partner=inv.get("client_company_name") or "",
                ico=inv.get("client_ic") or "",
                popis=popis,
                stredisko=stred,
                zaklad=_dec(inv.get("total_without_vat")),
                celkem=_dec(inv.get("total_with_vat")),
                polozky=None,
            )
            if s_polozkami:
                detail = detail or self._get(f"invoices/{inv['id']}")
                faktura.polozky = [
                    Polozka(kod=self._kod(p), nazev=p.get("description") or "", zaklad=_dec(p.get("total_without_vat")))
                    for p in detail.get("items") or []
                ]
            faktury.append(faktura)
        return faktury

    def over_spojeni(self):
        data = self._get("auth/api-me")
        firma = (data.get("supplier") or {}).get("name") or (data.get("supplier") or {}).get("company_name") or "?"
        uzivatel = (data.get("user") or {}).get("name") or "?"
        return f"{self.url} / firma {firma} / uživatel {uzivatel}"


def pro_napojeni(napojeni):
    """Ucetni system podle zaznamu NapojeniUcetnictvi, nebo None (Zadny)."""
    from core.models import NapojeniUcetnictvi

    if napojeni is None:
        return None
    if napojeni.system == NapojeniUcetnictvi.System.ABRA_FLEXI:
        return FlexiSystem()
    if napojeni.system == NapojeniUcetnictvi.System.MYUCTO:
        return MyUctoSystem(url=napojeni.myucto_url, token_promenna=napojeni.token_promenna)
    return None


def pro_pronajimatele(pronajimatel):
    from core.models import NapojeniUcetnictvi

    return pro_napojeni(NapojeniUcetnictvi.nacti(pronajimatel))


def pro_prikaz(site=None):
    """Pro porovnavaci prikazy: system pronajimatele arealu, bez arealu
    prvni napojeni (CALAMARI SE - jako pred rozdelenim po pronajimatelich).
    Zadny system = UcetniSystemError, at prikaz skonci srozumitelnou chybou."""
    from core.models import NapojeniUcetnictvi

    napojeni = NapojeniUcetnictvi.nacti(site.landlord if site is not None and site.landlord_id else None)
    system = pro_napojeni(napojeni)
    if system is None:
        kdo = napojeni.pronajimatel or "aplikaci"
        raise UcetniSystemError(f"Pro {kdo} není nastavený účetní systém (Nastavení → Napojení na účetnictví).")
    return system
