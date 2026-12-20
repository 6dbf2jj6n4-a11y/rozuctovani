"""
Zakladni entity: arealy/objekty, pronajimane prostory, klienti
a jejich karty (najemni vztahy s platnosti).
"""
import calendar
import re
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models

from core.storage import R2MediaStorage, zmensit_fotku


# Typy rozpoctu - sdileno mezi ServicePoolItem (vychozi typ) a AllocationKey
# (skutecny typ pouzity na konkretni karte klienta).
#
# "Podle vahy" je JEDEN typ. Drive byly dva - "na meridle" (submeter)
# a "bez meridla" (weighted_count) - jenze vypocet mezi nimi nikdy
# nerozlisoval: billing/engine.py se diva na to, jestli je na Klici
# vyplnene Meridlo, a podle toho vaha deli bud spotrebu toho meridla,
# nebo zbytek polozky zasobniku. Dva typy pro jednu vec jen matly a daly
# se nastavit proti skutecnosti (typ "bez meridla" s vyplnenym meridlem).
# Viz Daniel 2026-09-01, migrace 0092.
ALLOCATION_TYPE_CHOICES = [
    ("weighted_count", "Podle váhy"),
    ("fixed_amount", "Pevná částka"),
    ("area_price", "Dle výměry (m²)"),
]


class Site(models.Model):
    """Areal nebo objekt (prumyslovy areal, bytovy dum...)."""

    name = models.CharField("Název", max_length=200)
    address = models.CharField("Adresa", max_length=300, blank=True)
    lease_subject_text = models.TextField(
        "Vymezení předmětu nájmu (text čl. 1 Smlouvy)", blank=True,
        help_text=(
            "Používá se při generování Smlouvy (core/contract_generator.py). "
            "První řádek je úvodní věta (katastrální úřad, LV, obec, k.ú.), "
            "každý další řádek je jeden pozemek/budova z výčtu."
        ),
    )
    landlord = models.ForeignKey(
        "Client", null=True, blank=True, on_delete=models.PROTECT,
        related_name="owned_sites", verbose_name="Pronajímatel",
        limit_choices_to={"is_landlord": True},
        help_text=(
            "Subjekt, který tenhle areál pronajímá - vystupuje jako "
            "pronajímatel ve smlouvách, na kartách i ve fakturačních "
            "podkladech. Podle něj se taky pozná, jestli se areál počítá do "
            "koeficientu DPH (počítá se jen u plátce DPH)."
        ),
    )
    in_vat_coefficient = models.BooleanField(
        "Vstupuje do koeficientu DPH", default=True,
        help_text=(
            "Zapnuto: nájem z tohoto areálu se počítá do koeficientu DPH "
            "v Přehledu nájemného. Vypni u areálu, který pronajímá jiná osoba "
            "než plátce, za kterého se koeficient počítá - třeba areál vedený "
            "na fyzickou osobu. Slouží jen jako výchozí zaškrtnutí, v sestavě "
            "jde výběr areálů kdykoli změnit."
        ),
    )

    class Meta:
        verbose_name = "Areál / objekt"
        verbose_name_plural = "Areály / objekty"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Floorplan(models.Model):
    """Planek (2D pudorys) patra nebo budovy v arealu.

    V databazi je jen samotny SVG soubor - tvary ploch zustavaji ve vykresu,
    obsazenost v Kartach. Spojka je `id` polygonu, ktere se rovna nazvu
    Pronajimaneho prostoru s podtrzitkem misto mezery (`AB 3.03` ->
    `AB_3.03`). Rozliseni pronajimane/spolecne plochy urcuje vrstva ve
    vykresu. Podrobnosti a nastroje na pripravu podkladu viz core/floorplan.py.
    """

    site = models.ForeignKey(
        Site, on_delete=models.CASCADE, related_name="floorplans", verbose_name="Areál"
    )
    name = models.CharField(
        "Název", max_length=200,
        help_text="Např. „Administrativní budova – 2.NP“.",
    )
    # blank=True: vykres, ze ktereho se doopravdy kresli, sedi v `svg_text`
    # (viz read_svg). Planky nahrane prikazem nahrat_planky maji jen ten -
    # soubory maji i desitky MB a nahravat je jeste na R2 nema smysl. Dokud
    # bylo pole povinne, chtel po nich formular soubor pri KAZDEM ulozeni,
    # takze nesly ani prejmenovat. Ze plansek nezustane bez vykresu, hlida
    # clean() nize. Daniel 2026-08-25.
    svg = models.FileField(
        "Výkres (SVG)", upload_to="planky/", storage=R2MediaStorage(), blank=True,
        help_text=(
            "Plain/Inkscape SVG s vrstvami „podklad“, „Plochy_rentex“ a "
            "„Plochy_spolecne“. Každý tvar ve vrstvě Plochy_rentex musí mít "
            "id shodné s názvem Předmětu nájmu (mezera → podtržítko). "
            "Když už je výkres v databázi, soubor znovu nahrávat netřeba."
        ),
    )
    svg_text = models.TextField(
        "Obsah výkresu", blank=True, editable=False,
        help_text=(
            "Text nahraneho SVG. Puvodni soubor lezi na R2 (stejne jako foto "
            "odectu), tohle je jeho kopie v databazi pro vykreslovani: planek "
            "se cte pri KAZDEM zobrazeni stranky a jeden dotaz do Postgresu je "
            "rychlejsi a spolehlivejsi nez HTTP dotaz do objektoveho ulozistě."
        ),
    )
    order = models.IntegerField(
        "Pořadí", default=0,
        help_text="Menší číslo je výš. Typicky podle podlaží.",
    )
    is_active = models.BooleanField("Aktivní", default=True)
    note = models.CharField("Poznámka", max_length=300, blank=True)

    class Meta:
        verbose_name = "Plánek"
        verbose_name_plural = "Plánky"
        ordering = ["site", "order", "name"]

    def __str__(self):
        return f"{self.site} – {self.name}"

    def clean(self):
        """Planek se bez vykresu vykreslit neda - jenze soubor je potreba
        jen tehdy, kdyz uz jeho obsah nemame v databazi."""
        from django.core.exceptions import ValidationError

        if not self.svg and not self.svg_text:
            raise ValidationError(
                {"svg": "Nahraj výkres SVG – bez něj plánek není co kreslit."}
            )

    def save(self, *args, **kwargs):
        """Po nahrani noveho souboru si jeho obsah zkopiruje do `svg_text`.

        Deje se to JEN pri skutecnem nahrani (a kdyz je `svg_text` z nejakeho
        duvodu prazdny), ne pri kazdem ulozeni - jinak by pouhe prejmenovani
        planku v adminu prepsalo zmenseny text zpatky puvodnim, nafouklym
        souborem (viz akce „Zmenšit výkres“).

        `_committed` je vnitrni priznak FieldFile: False znamena, ze v poli
        sedi cerstve nahrany soubor, ktery se jeste neulozil.
        """
        novy_soubor = bool(self.svg) and not getattr(self.svg, "_committed", True)
        super().save(*args, **kwargs)
        if not novy_soubor and self.svg_text:
            return
        try:
            text = self._precti_soubor()
        except Exception:
            text = None
        if text and text != self.svg_text:
            self.svg_text = text
            super().save(update_fields=["svg_text"])

    def _precti_soubor(self):
        self.svg.open("rb")
        try:
            return self.svg.read().decode("utf-8")
        finally:
            self.svg.close()

    def read_svg(self):
        """Obsah vykresu jako text - primarne z databaze (viz save())."""
        if self.svg_text:
            return self.svg_text
        return self._precti_soubor()


class Unit(models.Model):
    """Pronajimany prostor v ramci arealu (kancelar, hala, byt...)."""

    site = models.ForeignKey(
        Site, on_delete=models.CASCADE, related_name="units", verbose_name="Areál"
    )
    name = models.CharField("Název / označení", max_length=200)
    area_m2 = models.DecimalField(
        "Výměra (m²)", max_digits=10, decimal_places=2, null=True, blank=True
    )
    description = models.CharField("Popis", max_length=300, blank=True)
    purpose = models.CharField("Účel", max_length=100, blank=True)
    rate_per_m2_year = models.DecimalField(
        "Sazba Kč/m²/rok", max_digits=10, decimal_places=2, null=True, blank=True
    )
    unit_type = models.CharField("Jednotka", max_length=10, blank=True, default="m2")
    is_residential = models.BooleanField(
        "Bytový prostor", default=False,
        help_text=(
            "Zapnuto = bytový prostor, vypnuto = nebytový. Nájem bytu je "
            "podle §56a vždy osvobozený od DPH a nelze ho zdanit ani "
            "nájemci, který je plátce - na rozdíl od nebytových prostor."
        ),
    )

    is_heated = models.BooleanField(
        "Vytápěný", default=False,
        help_text=(
            "Topí se v tomhle prostoru? Podle vytápěné plochy se dá rozúčtovat "
            "teplo - spravedlivěji než podle počtu radiátorů, který nebere "
            "ohled na velikost. Účel prostoru na to nestačí: v NJ jsou "
            "vytápěné i sklady v budově AB, kdežto plechový sklad vedle ne."
        ),
    )
    is_common = models.BooleanField(
        "Společná plocha", default=False,
        help_text=(
            "Prostor, který užívají všichni - šatny, sprchy, chodby, kotelna. "
            "Nepronajímá se, takže nepatří na žádnou Kartu: jeho náklad se "
            "rozpustí mezi nájemce poměrem jejich ploch, protože se do vah "
            "nezapočítá. V sestavě „Plochy bez karty“ se proto nehlásí jako "
            "chybějící."
        ),
    )
    radiator_count = models.PositiveIntegerField(
        "Počet radiátorů", null=True, blank=True,
        help_text=(
            "Kolik je v prostoru radiátorů. Teplo se dnes rozúčtovává podle "
            "vytápěné plochy, ale kdyby se mělo vrátit k radiátorům, stačí "
            "přepsat váhu na klíčích - údaj tím zůstává po ruce. Jen "
            "informativní, sám na výpočet nemá vliv."
        ),
    )
    heated_area_m2 = models.DecimalField(
        "Vytápěná plocha (m²)", max_digits=10, decimal_places=2,
        null=True, blank=True,
        help_text=(
            "Vyplň jen když se vytápěná část liší od celkové výměry - třeba "
            "hala, kde se temperuje jen dílna. Prázdné znamená, že se topí "
            "v celém prostoru."
        ),
    )

    vyrazeno_od = models.DateField(
        "Vyřazeno od", null=True, blank=True,
        help_text=(
            "Prostor se od tohoto dne už nepronajímá (zrušený, spojený s jiným, "
            "nepoužívaný). Od toho dne se přestane hlásit jako plocha bez karty "
            "– ve výpočtu, v sestavě i na Přehledu. Dřívější období zůstanou, "
            "jak byla. Prázdné = prostor se pronajímá."
        ),
    )

    class Meta:
        verbose_name = "Předmět nájmu"
        verbose_name_plural = "Předměty nájmu"
        ordering = ["site", "name"]

    def __str__(self):
        return f"{self.site} – {self.name}"

    @property
    def vytapena_plocha(self):
        """Kolik m² se v prostoru topí - 0 u nevytápěného.

        Bez vyplněné Vytápěné plochy se bere celá výměra; jedno místo
        pravdy pro klíče i sestavy, ať se to nepočítá pokaždé jinak."""
        if not self.is_heated:
            return Decimal("0")
        if self.heated_area_m2 is not None:
            return self.heated_area_m2
        return self.area_m2 or Decimal("0")


def normalizovat_telefon(hodnota):
    """Sjednoti zapis telefonu na "+420 123 456 789".

    Samotne cislo je VZDYCKY ve trojicich (XXX XXX XXX); predvolba se
    pise jen tam, kde ji nekdo napsal nebo kde je zeme jista. Prazdna
    hodnota (a samotna predvolba bez cisla) je prazdny retezec - klient
    bez telefonu ma mit pole prazdne. Daniel 2026-08-24.

    Zvlada bezne tvary, ktere clovek napise: 123456789, +420123456789,
    420123456789, 00420123456789, s mezerami i pomlckami. Napsanou
    predvolbu (420 i 421) vzdy respektuje - nikdy ji neprepisuje.

    Co nerozpozna (klapky, vic cisel v jednom poli, zahranicni predvolby
    mimo 420/421), vraci NEZMENENE - lepsi nechat, jak to nekdo zapsal,
    nez to prepsat na nesmysl. Viz konverzace s Danielem 2026-08-19."""
    if not hodnota:
        return ""
    text = hodnota.strip()
    cislice = re.sub(r"\D", "", text)
    if not cislice:
        return ""

    if text.startswith("00"):
        cislice = cislice[2:]

    # Samotna predvolba bez cisla neni telefon - klient, ktery telefon
    # nema, ma mit pole PRAZDNE, ne "+420 ". Daniel 2026-08-24.
    if cislice in ("420", "421"):
        return ""

    if len(cislice) == 12 and cislice[:3] in ("420", "421"):
        # predvolba je napsana - respektuje se, nic se nehada
        predvolba, zbytek = cislice[:3], cislice[3:]
    elif len(cislice) == 9 and cislice[0] in "67":
        # Cislo BEZ predvolby doplnujeme jen tam, kde je zeme jista:
        # 6xx/7xx jsou ceske mobily. Slovenske mobily zacinaji 9 a pevne
        # linky obou zemi 2-5, tam by slo o hadani 50 na 50.
        # Viz konverzace s Danielem 2026-08-19.
        predvolba, zbytek = "420", cislice
    elif len(cislice) == 9:
        # Devitimistne cislo, u ktereho se zeme hadat neda (pevna linka
        # nebo slovensky mobil). Predvolbu NEDOPLNUJEME - to by bylo
        # hadani 50 na 50 - ale do trojic ho rozdelit muzeme, cislo je
        # vzdycky ve tvaru XXX XXX XXX. Daniel 2026-08-24.
        predvolba, zbytek = "", cislice
    else:
        return text

    trojice = [zbytek[i:i + 3] for i in range(0, 9, 3)]
    cislo = " ".join(trojice)
    return "+{} {}".format(predvolba, cislo) if predvolba else cislo


def normalizovat_identifikator(hodnota):
    """Odstrani z ICO/DIC vsechny mezery.

    Nektera ICO prisla rozdelena po trojicich ("285 64 961"). Krome toho,
    ze v seznamu klientu vypadala nesourode, se takove ICO nedalo poslat
    do ARES a neshodlo se pri kontrole duplicity - core.admin.ico_lookup
    hleda na PRESNOU shodu, takze stejna firma zapsana obema zpusoby
    prosla jako dva ruzni klienti.

    Mezera uvnitr registracniho cisla je vzdycky jen zpusob zapisu, nikdy
    soucast hodnoty, takze se odstranuje i u zapisu s pismeny - DIC ma
    predponu zeme ("CZ 285 64 961" -> "CZ28564961") a bez toho by se
    pravidlo DIC vubec netyklo. Daniel 2026-08-24.

    Chybejici uvodni nuly se tu ZAMERNE nedoplnuji: kratke ICO znamena,
    ze i navazane udaje z ARES patri nekomu jinemu, a to resi az prikaz
    oprav_kratka_ica, ktery je zaroven znovu nacte."""
    if not hodnota:
        return ""
    return re.sub(r"\s+", "", hodnota.strip())


# Migrace 0084 si funkci importuje pod puvodnim jmenem - alias tu proto
# zustava, aby sla historie migraci prehrat i na cistou databazi.
normalizovat_ico = normalizovat_identifikator


def normalizovat_psc(hodnota):
    """Sjednoti zapis PSC na "620 00" - tri cislice, mezera, dve.

    Databaze mela oba tvary vedle sebe: rucne zapsana PSC s mezerou,
    ta z ARES bez ni (ares_client vraci holych pet cislic). Mezera je
    tady naopak SOUCASTI uredniho zapisu, na rozdil od ICO a DIC - viz
    normalizovat_identifikator. Daniel 2026-08-25.

    Prepisuje se jen to, co po odstraneni mezer da presne pet cislic
    (ceska i slovenska PSC). Cokoliv jineho - zahranicni PSC s pismeny
    nebo jinou delkou - zustava presne tak, jak to nekdo zapsal."""
    if not hodnota:
        return ""
    text = hodnota.strip()
    cislice = re.sub(r"\s+", "", text)
    if len(cislice) != 5 or not cislice.isdigit():
        return text
    return "{} {}".format(cislice[:3], cislice[3:])


class Client(models.Model):
    """Klient (najemce) - firma nebo osoba."""

    code = models.CharField("Kód", max_length=20, unique=True, blank=True)
    name = models.CharField("Název / jméno", max_length=200)
    is_active = models.BooleanField("Aktivní", default=True)
    is_landlord = models.BooleanField(
        "Pronajímatel", default=False,
        help_text=(
            "Klient, který sám pronajímá - vystupuje jako pronajímatel ve "
            "smlouvách a na kartách. Pronajímatelů může být víc (jiný "
            "subjekt pro jiný areál); který patří ke kterému areálu, se "
            "nastavuje u Areálu polem „Pronajímatel“."
        ),
    )

    street = models.CharField("Ulice", max_length=200, blank=True)
    street_number = models.CharField("Číslo", max_length=20, blank=True)
    zip_code = models.CharField("PSČ", max_length=10, blank=True)
    city = models.CharField("Město", max_length=100, blank=True)

    ico = models.CharField("IČO", max_length=20, blank=True)
    dic = models.CharField("DIČ", max_length=20, blank=True)
    vat_payer = models.BooleanField("Plátce DPH", default=False)

    class EntityType(models.TextChoices):
        LEGAL = "pravnicka", "Právnická osoba"
        NATURAL = "fyzicka", "Fyzická osoba"
        # Nepodnikatel - soukroma osoba, ale i SVJ nebo spolek. Z cele
        # sekce Identifikace se ho tyka jen IČO (SVJ/spolky ho maji) a
        # insolvence (osobni bankrot); zbytek se v adminu skryva a pri
        # ulozeni maze. Viz konverzace s Danielem 2026-08-19.
        NON_BUSINESS = "nepodnikatel", "Nepodnikatelský subjekt"

    entity_type = models.CharField(
        "Typ osoby", max_length=20, blank=True, choices=EntityType.choices,
    )
    birth_date = models.DateField("Datum narození", null=True, blank=True)

    class RegistrySource(models.TextChoices):
        COMMERCIAL = "obchodni", "Obchodní rejstřík"
        TRADE = "zivnostensky", "Živnostenský rejstřík"

    registry_source = models.CharField(
        "Zdroj údajů", max_length=20, blank=True, choices=RegistrySource.choices,
        help_text="Ze kterého rejstříku pochází identifikační údaje klienta (IČO, sídlo...).",
    )

    class InsolvencyStatus(models.TextChoices):
        NONE = "", "—"
        ACTIVE = "aktivni", "Aktivní insolvenční řízení"
        HISTORICAL = "historicky", "Dřívější insolvenční řízení (uzavřeno)"

    insolvency_status = models.CharField(
        "Insolvenční rejstřík", max_length=20, blank=True,
        choices=InsolvencyStatus.choices,
        help_text=(
            "Vyplňuje se automaticky měsíční kontrolou proti ARES "
            "(core/management/commands/zkontrolovat_rizika.py) - neupravuj ručně."
        ),
    )

    registry_court = models.CharField(
        "Rejstříkový soud", max_length=100, blank=True,
        help_text="Např. 'Krajský soud v Ostravě' - lze dohledat/ověřit přes ARES podle IČO.",
    )
    registry_section = models.CharField("Oddíl", max_length=20, blank=True)
    registry_insert = models.CharField("Vložka", max_length=20, blank=True)

    representative_name = models.CharField(
        "Zástupce (jméno)", max_length=200, blank=True,
        help_text="Např. 'Ing. Daniel DAVID' - u Pronajímatele se použije jako podpis ve Smlouvě.",
    )
    representative_role = models.CharField(
        "Zástupce (funkce)", max_length=200, blank=True,
        help_text="Např. 'jediný člen představenstva' nebo 'jednatel'.",
    )

    bank_name = models.CharField("Banka", max_length=50, blank=True)
    bank_account = models.CharField("Číslo účtu", max_length=50, blank=True)
    bank_code = models.CharField("Kód banky", max_length=10, blank=True)

    contact_email = models.EmailField("E-mail", blank=True)
    # Zadna vychozi hodnota: driv tu bylo default="+420 ", takze klient
    # bez telefonu mel v poli viset osamocenou predvolbu. Predvolbu
    # nabizi az combo ve formulari (core.admin.TelefonWidget), do
    # databaze se uklada jen skutecne cislo. Daniel 2026-08-24.
    contact_phone = models.CharField(
        "Telefon", max_length=50, blank=True,
        help_text="Číslo stačí napsat bez mezer, uloží se ve tvaru +420 123 456 789.",
    )

    class Meta:
        verbose_name = "Klient"
        verbose_name_plural = "Klienti"
        ordering = ["name"]

    def __str__(self):
        return self.name


    def save(self, *args, **kwargs):
        """Kdyz se klient prepne na neaktivniho, deaktivuji se i vsechny jeho
        (dosud aktivni) Karty - neaktivni klient nemuze mit aktivni kartu.

        Pronajimatel muze byt jen JEDEN - zaskrtnuti odznaci ostatni,
        stejne jako u Period.is_current. Cely model s jednim
        pronajimatelem pocita: bere se pres
        Client.objects.filter(is_landlord=True).first() (hlavicka
        zadavani odectu, generovani Smluv a Karet najemce), takze druhy
        oznaceny klient by se tise ignoroval podle poradi v DB. Viz
        konverzace s Danielem 2026-08-19."""
        # Telefon se sjednoti pri KAZDEM ulozeni (admin, seznam klientu,
        # importy i skripty), aby drzel jeden tvar - viz normalizovat_telefon.
        self.contact_phone = normalizovat_telefon(self.contact_phone)

        # ICO a DIC stejne tak - bez mezer, at se daji porovnavat
        # i posilat do ARES. Viz normalizovat_identifikator.
        self.ico = normalizovat_identifikator(self.ico)
        self.dic = normalizovat_identifikator(self.dic)

        # PSC naopak mezeru MA - je soucasti uredniho zapisu.
        # Viz normalizovat_psc.
        self.zip_code = normalizovat_psc(self.zip_code)

        # Zivnostnik nema rejstrikovy soud, oddil ani vlozku - to jsou
        # udaje z obchodniho rejstriku. Kdyz se klient prepne na fyzickou
        # osobu ze zivnostenskeho rejstriku, stare hodnoty se zahodi, aby
        # nezustaly viset v DB (v adminu se pole zaroven schovaji, viz
        # ClientAdmin.conditional_fields). Viz Daniel 2026-08-19.
        if (self.entity_type == self.EntityType.NATURAL
                and self.registry_source == self.RegistrySource.TRADE):
            self.registry_court = ""
            self.registry_section = ""
            self.registry_insert = ""

        # Nepodnikatelsky subjekt (soukroma osoba, SVJ, spolek) - z cele
        # Identifikace mu zustava jen IČO a insolvence, zbytek se zahodi,
        # aby v DB nezustaly stare hodnoty po prepnuti typu osoby. Plati
        # i pro importy a skripty, proto to visi na save(), ne na
        # formulari (v adminu se pole zaroven skryvaji, viz
        # ClientAdmin.conditional_fields).
        if self.entity_type == self.EntityType.NON_BUSINESS:
            self.dic = ""
            self.vat_payer = False
            self.registry_source = ""
            self.registry_court = ""
            self.registry_section = ""
            self.registry_insert = ""
            self.representative_name = ""
            self.representative_role = ""

        # Datum narozeni ma jen osoba, ne firma - po prepnuti typu osoby
        # nesmi zustat v DB.
        if self.entity_type not in (self.EntityType.NATURAL, self.EntityType.NON_BUSINESS):
            self.birth_date = None

        # Karty se pri deaktivaci klienta NEMENI - o jejich platnosti
        # rozhoduji jen data Platnost od/do. Na neukoncenou Kartu
        # neaktivniho klienta upozorni admin. Daniel 2026-10-28.
        super().save(*args, **kwargs)


class Contract(models.Model):
    """Smlouva (najemni) uzavrena s klientem."""

    client = models.ForeignKey(
        Client, on_delete=models.CASCADE, related_name="contracts", verbose_name="Klient"
    )
    site = models.ForeignKey(
        Site, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="contracts", verbose_name="Areál",
        help_text="Potřeba pro záhlaví generovaného dokumentu smlouvy.",
    )
    number = models.CharField("Číslo smlouvy", max_length=50, blank=True)
    signed_on = models.DateField("Datum podpisu", null=True, blank=True)
    valid_from = models.DateField("Platnost od", null=True, blank=True)
    valid_to = models.DateField(
        "Platnost do", null=True, blank=True,
        help_text="Prázdné = na dobu neurčitou.",
    )
    notice_period_months = models.PositiveIntegerField(
        "Výpovědní lhůta (měsíce)", null=True, blank=True
    )

    deposit_czk = models.DecimalField(
        "Kauce (Kč)", max_digits=12, decimal_places=2, null=True, blank=True
    )
    deposit_paid = models.BooleanField("Kauce zaplacena", default=False)

    insurance_amount_czk = models.DecimalField(
        "Částka pojištění (Kč)", max_digits=12, decimal_places=2, null=True, blank=True
    )

    has_inflation_clause = models.BooleanField("Inflační doložka", default=False)
    inflation_increase_from = models.DateField(
        "Inflační navýšení platí od", null=True, blank=True,
        help_text="Jen pokud je zaškrtnutá inflační doložka.",
    )

    invoicing_email = models.EmailField(
        "E-mail pro elektronickou fakturaci", blank=True,
        help_text="Pokud se liší od kontaktního e-mailu klienta.",
    )

    representative_name = models.CharField("Zastupuje (jméno)", max_length=200, blank=True)
    representative_role = models.CharField(
        "Zastupuje (funkce)", max_length=100, blank=True,
        help_text="Např. 'jednatel', 'na základě plné moci'.",
    )

    # Soubor na Cloudflare R2, ne na disk kontejneru - ten se pri kazdem
    # nasazeni vymaze a smlouvy (i rucne upravene a nahrane) mizely.
    # Daniel 2026-10-01.
    document = models.FileField(
        "Dokument smlouvy", upload_to="smlouvy/", null=True, blank=True,
        storage=R2MediaStorage(),
    )
    note = models.TextField("Poznámka", blank=True)

    class Meta:
        verbose_name = "Smlouva"
        verbose_name_plural = "Smlouvy"
        ordering = ["-valid_from"]

    def __str__(self):
        return ""

    def save(self, *args, **kwargs):
        """Smlouva na dobu urcitou ukoncuje i sve Karty.

        Karty, ktere koncily se smlouvou (Platnost do = puvodni konec
        smlouvy) nebo konec nemely, se posunou na novy konec smlouvy -
        jinak by prodlouzeni smlouvy dodatkem nechalo Kartu skoncit
        driv. Daniel 2026-10-28 (MI Roads)."""
        puvodni_konec = None
        if self.pk:
            puvodni_konec = (Contract.objects.filter(pk=self.pk)
                             .values_list("valid_to", flat=True).first())
        super().save(*args, **kwargs)
        if self.pk and self.valid_to != puvodni_konec:
            karty = self.cards.filter(
                models.Q(valid_to__isnull=True) | models.Q(valid_to=puvodni_konec))
            if self.valid_to:
                karty = karty.filter(valid_from__lte=self.valid_to)
            for karta in karty:
                karta.valid_to = self.valid_to
                karta.save(update_fields=["valid_to"])


def navrh_zdroje_vahy(service_item, meter=None):
    """Odkud brat vahu, kdyz to nikdo nerekl - podle ostatnich Karet.

    Vezme se zdroj, ktery u stejne polozky a meridla pouziva vetsina
    platnych Klicu "Podle vahy" (T_INDIVIDUALNI -> vytapena plocha,
    T_SPOLECNA -> osoby, snih -> plocha...). Kdyz vetsina vahu zadava
    rucne, nebo zadne Klice nejsou, vrati "" - pak zustava rucni Hodnota.
    Daniel 2026-10-28: "vyberu sice dle vahy, ale u T_INDIVIDUALNI je
    potreba zadat plochu, ale ja to nevim"."""
    from collections import Counter

    from django.utils import timezone

    klice = (AllocationKey.objects
             .filter(karta_plati_q(timezone.localdate(), prefix="client_card__"),
                     service_item=service_item, meter=meter,
                     allocation_type=AllocationKey.AllocationType.WEIGHTED_COUNT)
             .values_list("weight_source", flat=True))
    pocty = Counter(klice)
    if not pocty:
        return ""
    zdroj, kolik = pocty.most_common(1)[0]
    return zdroj if kolik * 2 > sum(pocty.values()) else ""


def karta_plati_q(od, do=None, prefix=""):
    """Q pro Karty platne aspon jeden den mezi `od` a `do` (bez `do` k datu `od`).

    Jediny zdroj pravdy o platnosti Karty jsou data Platnost od/do. Driv
    vedle nich zil jeste rucni/automaticky priznak Aktivni a ty dve veci
    se rozchazely (Karty od 1. 10. "neaktivni", skoncene "aktivni") -
    prevod z planku pak klientovu Kartu nevidel a zakladal novou jen
    s jednou plochou. Daniel 2026-10-28.

    `prefix` je cesta ke Karte z jineho modelu, napr. "card__" nebo
    "client_card__"."""
    do = do or od
    return (models.Q(**{prefix + "valid_from__lte": do})
            & (models.Q(**{prefix + "valid_to__isnull": True})
               | models.Q(**{prefix + "valid_to__gte": od})))


class ClientCardQuerySet(models.QuerySet):
    def platne_k(self, datum):
        """Karty platne k datu."""
        return self.filter(karta_plati_q(datum))

    def platne_v(self, od, do):
        """Karty platne aspon jeden den v rozsahu (napr. v Obdobi)."""
        return self.filter(karta_plati_q(od, do))

    def neskoncene_k(self, datum):
        """Platne k datu nebo teprve pripravene (zacnou pozdeji)."""
        return self.filter(models.Q(valid_to__isnull=True) | models.Q(valid_to__gte=datum))


class ClientCard(models.Model):
    """Karta klienta - vazba klienta na konkretni pronajaty prostor s obdobim platnosti.

    Jestli Karta plati, rika JEN Platnost od/do (viz karta_plati_q a
    vlastnost stav) - zadny priznak Aktivni uz neexistuje."""

    STAV_PRIPRAVENA = "pripravena"
    STAV_PLATI = "plati"
    STAV_SKONCILA = "skoncila"
    STAVY = {
        STAV_PRIPRAVENA: "Připravená",
        STAV_PLATI: "Platí",
        STAV_SKONCILA: "Skončila",
    }

    objects = ClientCardQuerySet.as_manager()

    client = models.ForeignKey(
        Client, on_delete=models.CASCADE, related_name="cards", verbose_name="Klient"
    )
    unit = models.ForeignKey(
        Unit, on_delete=models.SET_NULL, related_name="cards", verbose_name="Prostor",
        null=True, blank=True
    )
    valid_from = models.DateField("Platnost od")
    valid_to = models.DateField("Platnost do", null=True, blank=True)
    signed_on = models.DateField(
        "Datum podpisu", null=True, blank=True,
        help_text="Tiskne se na Kartu nájemce (Příloha č. 1). Pokud není vyplněno, předvyplní se při uložení podle Platnost od.",
    )
    contract = models.ForeignKey(
        "Contract", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="cards", verbose_name="Smlouva",
        help_text=(
            "Smlouva, ke které je tahle Karta přílohou. Smlouva se během "
            "nájmu nemění, kdežto Karet může mít klient v čase víc - mění "
            "se jimi předmět nájmu, aniž by se sepisoval nový dodatek. "
            "Nechej prázdné u Karet, které ke smlouvě nepatří."
        ),
    )
    note = models.CharField("Poznámka", max_length=300, blank=True)
    external_id = models.IntegerField("Původní ID (IDK)", null=True, blank=True)
    description = models.CharField("Popis karty", max_length=200, blank=True)
    # Osoby patri klientovi, ne mistnosti - pri dvou kancelarich neni kam
    # je rozdelit. Klice se zdrojem vahy "Pocet osob z karty" z nej berou
    # vahu samy, takze se zadava jednou za kartu. Viz Daniel 2026-09-25.
    pocet_osob = models.PositiveIntegerField(
        "Počet osob", null=True, blank=True,
        help_text=(
            "Kolik lidí klient v pronajatých prostorách má. Klíče s váhou "
            "„Počet osob z karty“ (voda, teplá voda, úklid…) si ho vezmou "
            "samy - zadává se jednou za kartu, ne u každého klíče."
        ),
    )
    # Teplou vodu nepouziva vzdy cely tym (sklad, dilna) - proto zvlast.
    # TUV klice berou JEN tohle pole, bez dosazovani z Poctu osob - kdyz
    # je prazdne, je to chyba a vypocet na ni upozorni. Viz Daniel 2026-09-25.
    pocet_osob_tuv = models.PositiveIntegerField(
        "Počet osob pro TUV", null=True, blank=True,
        help_text=(
            "Kolik lidí používá teplou vodu. Klíče s váhou „Počet osob pro "
            "TUV z karty“ berou JEN tohle pole (ne Počet osob) - u karty "
            "s klíči na TUV musí být vyplněné, i když je číslo stejné."
        ),
    )
    # Na R2 ze stejneho duvodu jako Contract.document (Daniel 2026-10-01).
    document = models.FileField(
        "Vygenerovaný dokument (Karta nájemce)", upload_to="karty/", null=True, blank=True,
        storage=R2MediaStorage(),
    )
    po_number_rent = models.CharField(
        "Číslo objednávky - nájemné", max_length=100, blank=True,
        help_text="Někteří klienti vyžadují uvést na faktuře za nájemné - vázané na tuto Kartu.",
    )
    po_number_services = models.CharField(
        "Číslo objednávky - energie a služby", max_length=100, blank=True,
        help_text="Někteří klienti vyžadují uvést na faktuře/vyúčtování za energie a služby - vázané na tuto Kartu.",
    )
    # Najem je podle §56a osvobozeny; jsou-li platci obe strany, DPH se
    # pripocist MUZE, ale nemusi. Bez prepinace aplikace u dvou platcu
    # danila vzdy. Pravidlo zije v CardUnit.najem_lze_zdanit - plati tak
    # stejne pro Kartu v PDF, Prehled najemneho i koeficient DPH.
    # Daniel 2026-10-15.
    najem_bez_dph = models.BooleanField(
        "Nájem bez DPH (osvobozeno)", default=False,
        help_text=(
            "Zapni, když jsou plátci obě strany, ale nájem se podle §56a "
            "nechává osvobozený. Bez zaškrtnutí se u dvou plátců k nájemnému "
            "DPH připočítává. U neplátce nebo bytu nemá vliv - tam se nájem "
            "nedaní nikdy."
        ),
    )

    class Meta:
        verbose_name = "Karta klienta"
        verbose_name_plural = "Karty klientů"
        ordering = ["client", "valid_from"]

    def __str__(self):
        parts = [str(self.client)]
        if self.unit:
            parts.append(str(self.unit))
        if self.valid_from:
            parts.append(f"od {self.valid_from:%-m/%Y}")
        return " – ".join(parts)

    def save(self, *args, **kwargs):
        """Pokud Popis karty neni vyplneny, dopocita se ve formatu "Karta
        {kod klienta} {rok platnosti} - {poradi karty klienta v tom
        roce}" - stejna konvence, jakou uz maji stavajici karty z
        importu (napr. "Karta ANDELE 2026 - 1"), aby ji Daniel nemusel
        pri zakladani nove karty psat rucne."""
        if not self.description and self.client_id and self.valid_from:
            year = self.valid_from.year
            order = ClientCard.objects.filter(
                client_id=self.client_id, valid_from__year=year
            ).exclude(pk=self.pk).count() + 1
            self.description = f"Karta {self.client.code} {year} - {order}"
            # Areal na konec - CALAMARI ma Karty ve FM i NJ a bez nej se
            # nedaly rozeznat (Daniel 2026-10-29). U nove Karty jeste
            # Plochy nejsou, areal pak doplni prvni Plocha (CardUnit.save).
            arealy = list(self.sites()) if self.pk else []
            if len(arealy) == 1:
                self.description += f" {arealy[0].name}"
        if not self.signed_on and self.valid_from:
            self.signed_on = self.valid_from
        # Smlouva na dobu urcitou: Karta bez konce konci se smlouvou.
        # Daniel 2026-10-28 (MI Roads).
        if self.valid_to is None and self.contract_id and self.contract.valid_to:
            self.valid_to = self.contract.valid_to
            if "update_fields" in kwargs and kwargs["update_fields"] is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "valid_to"}
        super().save(*args, **kwargs)

    def doplnit_areal_do_popisu(self):
        """Doplni areal do automatickeho Popisu ("Karta CSE 2026 - 8" ->
        "Karta CSE 2026 - 8 NJ"), kdyz ho jeste nema. Rucne psane Popisy
        se nemeni. Vola se po pridani Plochy - teprve pak je areal znamy."""
        import re

        if not self.client_id:
            return
        vzor = r"^Karta %s \d{4} - \d+" % re.escape(self.client.code)
        shoda = re.match(vzor + r"(?P<zbytek>( \(.*\))?)$", self.description or "")
        if not shoda:
            return
        arealy = list(self.sites())
        if len(arealy) != 1:
            return
        zaklad = self.description[: shoda.start("zbytek")]
        self.description = f"{zaklad} {arealy[0].name}{shoda.group('zbytek')}"
        self.save(update_fields=["description"])

    @property
    def stav(self):
        """Pripravena / Plati / Skoncila - k dnesku, jen podle dat."""
        from django.utils import timezone

        dnes = timezone.localdate()
        if self.valid_from and self.valid_from > dnes:
            return self.STAV_PRIPRAVENA
        if self.valid_to and self.valid_to < dnes:
            return self.STAV_SKONCILA
        return self.STAV_PLATI

    def get_stav_display(self):
        return self.STAVY[self.stav]

    def plati_v(self, od, do=None):
        """Plati Karta aspon jeden den mezi `od` a `do`?"""
        do = do or od
        return self.valid_from <= do and (self.valid_to is None or self.valid_to >= od)

    def clean(self):
        if self.valid_to and self.valid_to < self.valid_from:
            raise ValidationError("Datum 'platnost do' nesmí být dříve než 'platnost od'.")
        # Karta bez jedine Plochy je nesmysl - nema se z ceho pocitat najem
        # ani na co navazat Klice, a v sestavach se tise preskakuje, takze
        # si ji nikdo nevsimne. Kontroluje se jen u ulozene karty: pri
        # zakladani Plochy jeste neexistuji (vznikaji az po Karte, ktera je
        # jejich cizim klicem) - tam to hlida formular v adminu, viz
        # core.admin.CardUnitInlineFormSet. Viz Daniel 2026-08-25.
        if self.pk and not self.card_units.exists():
            raise ValidationError(
                "Karta musí mít aspoň jednu Plochu - přidej ji v sekci "
                "„Plochy a nájemné“."
            )
        # Jedna Karta = jeden areál. Pronajimatel je vlastnosti arealu
        # (Site.landlord), takze Karta pres dva arealy by mela dva
        # pronajimatele - jednu smlouvu by podepisovaly dve ruzne osoby
        # a michalo by se na ni platcovstvi DPH. Kdyz ma najemce plochy
        # ve dvou arealech, patri to na dve Karty - presne tak to ma
        # CALAMARI SE (FM a NJ zvlast). Viz Daniel 2026-09-08.
        if self.pk:
            arealy = list(self.sites())
            if len(arealy) > 1:
                raise ValidationError(
                    "Karta míchá plochy z víc areálů (%s). Jedna Karta patří "
                    "vždy jednomu areálu - pronajímatel je vlastnost areálu, "
                    "takže by ji podepisovaly dvě různé osoby. Rozděl ji na "
                    "dvě Karty, každou za svůj areál."
                    % ", ".join(sorted(s.name for s in arealy))
                )
        # Smlouva a Karta musi patrit tomutez pronajimateli. Smlouva smi
        # zahrnovat vic arealu (FM i NJ jsou CALAMARI SE), ale ne areal
        # jine osoby - jednu smlouvu nepodepisuji dva pronajimatele.
        # Viz Daniel 2026-09-08.
        if self.pk and self.contract_id and self.contract.site_id:
            muj = self.landlord
            smluvni = self.contract.site.landlord
            if muj and smluvni and muj != smluvni:
                raise ValidationError(
                    "Smlouva č. %s patří pronajímateli %s, ale plochy Karty "
                    "jsou v areálu, který pronajímá %s. Jedna smlouva nemůže "
                    "mít dva pronajímatele."
                    % (self.contract.number or "bez čísla", smluvni, muj)
                )
        conflict = self.active_card_conflict()
        if conflict:
            raise ValidationError(
                f"Klient {self.client} má ve stejném areálu Kartu "
                f"{conflict.description}, jejíž platnost se s touto překrývá "
                f"– obě by si braly podíl. Ukonči dřívější Kartu (Platnost do) "
                f"den před začátkem téhle."
            )

    def sites(self):
        """Arealy, do kterych karta zasahuje - podle ulozenych Ploch (CardUnit)."""
        return Site.objects.filter(units__card_units__card_id=self.pk).distinct()

    def active_card_conflict(self):
        """Vrati jinou kartu stejneho klienta ve stejnem arealu s prekryvajici
        se platnosti, pokud existuje - jinak None. Areal karty se pozna jen podle jiz ulozenych
        Ploch (CardUnit), takze u nove karty bez ulozenych ploch (self.pk je
        None, nebo karta jeste zadne Plochy nema) konflikt zjistit nejde -
        zkontroluje se az pri pristim ulozeni, kdy uz Plochy existuji."""
        from django.db.models import Q

        if not self.pk:
            return None
        my_sites = set(self.sites())
        if not my_sites:
            return None
        others = ClientCard.objects.filter(client_id=self.client_id).exclude(pk=self.pk)
        # Konflikt je jen tehdy, kdyz se platnosti PREKRYVAJI. Navazujici
        # karty (jedna konci 31. 7., dalsi zacina 1. 8.) jsou bezny stav -
        # tak je zaklada i prevod ploch z planku. Bez tehle podminky se
        # navazujici karty hlasily navzajem a nesla ulozit ani jedna.
        # Viz Daniel 2026-08-26 (CALAMARI SE mela v NJ tri navazujici).
        others = others.filter(
            Q(valid_to__isnull=True) | Q(valid_to__gte=self.valid_from)
        )
        if self.valid_to:
            others = others.filter(valid_from__lte=self.valid_to)
        for other in others:
            if my_sites & set(other.sites()):
                return other
        return None

    def active_days_in_period(self, period_start, period_end):
        start = max(self.valid_from, period_start)
        end = min(self.valid_to or period_end, period_end)
        if end < start:
            return 0
        return (end - start).days + 1

    @property
    def landlord(self):
        """Pronajimatel teto karty - podle arealu jejich ploch.

        Karta by mela drzet plochy jednoho arealu; kdyby jich mela vic,
        vezme se prvni s vyplnenym pronajimatelem. Viz Site.landlord."""
        for cu in self.card_units.select_related("unit__site__landlord"):
            if cu.unit and cu.unit.site and cu.unit.site.landlord_id:
                return cu.unit.site.landlord
        return None

    @property
    def plocha_celkem(self):
        """Soucet vymer vsech Ploch karty - vaha pro sluzby placene podle
        velikosti pronajateho (ostraha, odvoz odpadu, uklid snehu).

        Bere vymeru z Karty, ne z Prostoru: hala se casto deli mezi vic
        najemcu a kazdy ma na sve karte svuj dil (F 2.01 na FM je 322 m2,
        z toho Artalo 151, LogicVision 151 a Detektivo 20)."""
        return sum(
            (Decimal(str(cu.area_m2 or 0)) for cu in self._plochy_karty()),
            Decimal("0"),
        )

    def _plochy_karty(self):
        """Plochy karty i s Prostorem - z prefetch_related, kdyz je
        nachystany (sloupec podil v adminu pocita vahy desitek karet
        najednou), jinak jednim dotazem."""
        # Neulozena karta (formular Pridat kartu) jeste zadne Plochy nema -
        # a Django se na plochy neulozeneho zaznamu odmita zeptat
        # (ValueError "needs to have a primary key value"). Sablona sekce
        # Vytapene plochy se pta na vytapena_plocha i u nove karty, takze
        # Pridat kartu koncilo chybou 500. Daniel 2026-10-01.
        if self.pk is None:
            return []
        if "card_units" in getattr(self, "_prefetched_objects_cache", {}):
            return self.card_units.all()
        return self.card_units.select_related("unit")

    @property
    def vytapena_plocha(self):
        """Kolik m2 se na teto karte topi - soucet pres vsechny Plochy.

        Podle tohohle cisla se deli teplo (viz AllocationKey.vaha se
        zapnutym "Vaha = vytapena plocha karty"), takze ho ma smysl videt
        i ve formulari Karty pod sekci Teplo - Daniel 2026-09-05."""
        return sum(
            (cu.vytapena_plocha for cu in self._plochy_karty()),
            Decimal("0"),
        )

    @property
    def site(self):
        """Areal karty (podle prvni plochy) - kvuli dokladum, ktere potrebuji
        vedet, ke kteremu arealu karta patri."""
        for cu in self.card_units.select_related("unit__site"):
            if cu.unit and cu.unit.site:
                return cu.unit.site
        return None

    def rent_for_period(self, period, units=None):
        """Najem karty za dane obdobi, zkraceny podle poctu aktivnich dni.

        `units` omezi vypocet jen na vyjmenovane Plochy karty (CardUnit) -
        pouziva se, kdyz je sestava vyfiltrovana na jeden areal a karta
        zasahuje do vic arealu. Bez nej se scitaji vsechny plochy karty.

        Soucet CardUnit.monthly_rent (plocha x sazba / 12) vynasobeny
        pomerem aktivnich dni karty k delce obdobi - kdyz platnost zacne
        nebo skonci uprostred mesice, plati klient jen pomernou cast,
        stejne jako u pausalu a vazenych podilu ve vyuctovani sluzeb
        (viz billing/engine.py _kraceno_dny). Karta platna cely mesic
        vraci presne to, co drive, takze se dosavadni cisla nemeni.

        Zaokrouhluje se NAHORU na cele koruny (ROUND_CEILING) - tak se
        najemne skutecne fakturuje, viz report Prehled najemneho.
        Viz konverzace s Danielem 2026-08-17."""
        from decimal import ROUND_CEILING

        raw = sum(
            (cu.monthly_rent or Decimal("0")
             for cu in (self.card_units.all() if units is None else units)),
            Decimal("0"),
        )
        if not raw:
            return Decimal("0")
        period_start, period_end = period.date_range()
        active_days = self.active_days_in_period(period_start, period_end)
        if active_days <= 0:
            return Decimal("0")
        dnu = period.days_in_period
        if active_days < dnu:
            raw = raw * Decimal(active_days) / Decimal(dnu)
        return raw.quantize(Decimal("1"), rounding=ROUND_CEILING)

    def rent_not_invoiced_for_period(self, period, units=None):
        """Nefakturovana cast najmu za obdobi, krácená stejne jako
        rent_for_period - je to soucast najmu, takze u karty platne jen
        cast mesice se krati se zbytkem.

        `units` omezi vypocet na vyjmenovane Plochy - viz rent_for_period.

        Scita se z jednotlivych Ploch karty (CardUnit.rent_not_invoiced) -
        najemne neni Trida a nema Klice, takze i tahle odchylka patri
        primo k Plose, ne na Kartu. Viz konverzace s Danielem 2026-08-19
        (klient plati cast najmu bez dokladu)."""
        from decimal import ROUND_CEILING

        raw = sum(
            (cu.rent_not_invoiced or Decimal("0")
             for cu in (self.card_units.all() if units is None else units)),
            Decimal("0"),
        )
        if not raw:
            return Decimal("0")
        period_start, period_end = period.date_range()
        active_days = self.active_days_in_period(period_start, period_end)
        if active_days <= 0:
            return Decimal("0")
        dnu = period.days_in_period
        if active_days < dnu:
            raw = raw * Decimal(active_days) / Decimal(dnu)
        return raw.quantize(Decimal("1"), rounding=ROUND_CEILING)

    def create_exact_copy(self, client=None, valid_from=None):
        """Vytvori presnou kopii teto karty (plochy i klice 1:1 z originalu).
        Zamerne NEPOUZIVA CardUnit.save()/create_default_keys() (ktere by
        klice odvozovaly znovu z vychozich sluzeb plochy - UnitService) -
        misto toho se kazdy AllocationKey originalu zkopiruje presne tak,
        jak je (vc. pripadnych rucnich uprav hodnoty/mericí)."""
        units = list(self.card_units.all())
        keys = list(self.allocation_keys.all())

        new_card = ClientCard(
            client=client or self.client,
            unit=self.unit,
            valid_from=valid_from or self.valid_from,
            valid_to=self.valid_to,
            note=self.note,
            description=f"{self.description} (kopie)",
            external_id=None,
            # Smlouva patri klientovi - kopie na jineho klienta ji nedostane.
            contract=self.contract if client in (None, self.client) else None,
            # Bez nich by kopie mela u vody/TUV vahu 0 - klice s vahou
            # z Poctu osob ctou jen pole na Karte (Daniel 2026-09-27).
            pocet_osob=self.pocet_osob,
            pocet_osob_tuv=self.pocet_osob_tuv,
            najem_bez_dph=self.najem_bez_dph,
        )
        new_card.save()

        CardUnit.objects.bulk_create([
            CardUnit(
                card=new_card, unit=cu.unit,
                rate_per_m2=cu.rate_per_m2, area_m2_override=cu.area_m2_override,
                # Bez nich by kopie prisla o pevne sjednany najem (KJO,
                # INNEXUM...) - Daniel 2026-09-27.
                monthly_rent_override=cu.monthly_rent_override,
                rent_not_invoiced=cu.rent_not_invoiced,
            )
            for cu in units
        ])
        AllocationKey.objects.bulk_create([
            AllocationKey(
                client_card=new_card,
                service_item=key.service_item,
                allocation_type=key.allocation_type,
                value=key.value,
                # Bez weight_source by kopie klice s dopoctenou vahou mela
                # Hodnotu prazdnou a zadny zdroj, tedy vahu 0 - novou kartu
                # by to tise vyradilo z deleni. Prave to potkalo novou kartu
                # Tanecni skupiny u ostrahy, odvozu odpadu a snehu.
                # Viz Daniel 2026-09-07.
                weight_source=key.weight_source,
                unit_price=key.unit_price,
                is_billed=key.is_billed,
                meter=key.meter,
                unit=key.unit,
                deduct_from_pool=key.deduct_from_pool,
                valid_from=key.valid_from,
                valid_to=key.valid_to,
            )
            for key in keys
        ])
        return new_card


class Period(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Otevřeno"
        CLOSED = "closed", "Uzavřeno"

    year = models.PositiveIntegerField("Rok")
    month = models.PositiveSmallIntegerField("Měsíc")
    status = models.CharField("Stav", max_length=10, choices=Status.choices, default=Status.OPEN)
    is_current = models.BooleanField(
        "Aktuální období", default=False,
        help_text=(
            "Období, se kterým se právě pracuje - předvyplní se ve všech "
            "sestavách. Není to totéž co kalendářní měsíc: v srpnu se běžně "
            "rozúčtovává červenec. Aktuální může být vždy jen jedno období, "
            "zaškrtnutím se ostatní automaticky odznačí."
        ),
    )
    vat_rate = models.DecimalField(
        "Sazba DPH (%)", max_digits=5, decimal_places=2, default=Decimal("21"),
        help_text=(
            "Základní sazba DPH platná v tomto období - používá se ve sloupcích "
            "„vč. DPH\" v Přehledu nájemného. Je u období, aby změna sazby "
            "neovlivnila zpětně už uzavřená období."
        ),
    )

    class Meta:
        verbose_name = "Období"
        verbose_name_plural = "Období"
        unique_together = ("year", "month")
        ordering = ["-year", "-month"]

    def __str__(self):
        return f"{self.month:02d}/{self.year}"

    def date_range(self):
        first_day = date(self.year, self.month, 1)
        last_day_num = calendar.monthrange(self.year, self.month)[1]
        last_day = date(self.year, self.month, last_day_num)
        return first_day, last_day

    @property
    def days_in_period(self):
        first_day, last_day = self.date_range()
        return (last_day - first_day).days + 1

    def previous_period(self):
        if self.month == 1:
            prev_year, prev_month = self.year - 1, 12
        else:
            prev_year, prev_month = self.year, self.month - 1
        return Period.objects.filter(year=prev_year, month=prev_month).first()

    def save(self, *args, **kwargs):
        """Aktuální období může být jen jedno - zaškrtnutí odznačí ostatní."""
        super().save(*args, **kwargs)
        if self.is_current:
            Period.objects.exclude(pk=self.pk).filter(is_current=True).update(is_current=False)

    @classmethod
    def current(cls):
        """Období, které se má v sestavách předvyplnit.

        Primárně to, které je ručně označené jako Aktuální (is_current) -
        pracovní období totiž není totéž co kalendářní měsíc: v srpnu se
        běžně rozúčtovává červenec, takže si ho Daniel nastavuje sám
        (viz konverzace 2026-08-15).

        Když žádné označené není, spadne se na kalendářní odhad: období
        dnešního měsíce, jinak nejnovější už začaté (ne budoucí), a kdyby
        v DB byla jen budoucí, tak nejbližší z nich. Ten fallback tu je
        proto, že dřív se všude používalo `Period.objects.first()`
        (= nejnovější podle Meta.ordering) a od zavedení tlačítka
        "Generovat pro celý rok" jsou v DB i budoucí měsíce, takže
        sestavy najížděly třeba na prosinec. Vrací None jen když není
        žádné období.
        """
        marked = cls.objects.filter(is_current=True).first()
        if marked is not None:
            return marked
        today = date.today()
        exact = cls.objects.filter(year=today.year, month=today.month).first()
        if exact is not None:
            return exact
        started = cls.objects.filter(
            models.Q(year__lt=today.year)
            | models.Q(year=today.year, month__lt=today.month)
        ).first()
        if started is not None:
            return started
        return cls.objects.order_by("year", "month").first()


class InflationRate(models.Model):
    """Mira inflace pro dany rok - pouziva se pri hromadnem generovani
    novych Karet klientu se smlouvou s inflacni dolozkou (viz
    ContractAdmin.generovat_karty_inflace)."""

    year = models.PositiveIntegerField("Rok", unique=True)
    percent = models.DecimalField("Míra inflace (%)", max_digits=5, decimal_places=2)

    class Meta:
        verbose_name = "Míra inflace"
        verbose_name_plural = "Míry inflace"
        ordering = ["-year"]

    def __str__(self):
        return f"{self.year}: {self.percent} %"


class Meter(models.Model):
    class ReadingMode(models.TextChoices):
        STATE = "state", "Stavy (kumulativní odečet, spotřeba = rozdíl mezi obdobími)"
        CONSUMPTION = "consumption", "Spotřeba za období (dodavatel hlásí rovnou spotřebu, ne stav)"
        # Pseudomeridla pro deleni tepla NJ na spolecnou a individualni cast
        # (Daniel 2026-09-27): "spotreba" = soucet vytapenych m2 Prostoru
        # arealu, pocita se sama, zadne odecty. Pomer spolecne/ostatni se
        # tak srovna sam, kdyz pribude nebo se zmeni Prostor.
        VYTAPENA_SPOLECNA = "vyt_spolecna", "Vytápěná plocha společných prostor (m², počítá se sama)"
        VYTAPENA_OSTATNI = "vyt_ostatni", "Vytápěná plocha ostatních prostor (m², počítá se sama)"

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="meters", verbose_name="Areál")
    parent_meter = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT,
        related_name="children", verbose_name="Nadřazené měřidlo"
    )
    code = models.CharField(
        "Kód", max_length=50, blank=True,
        help_text="Krátký kód pro odkazování ve vzorcích virtuálních měřičů (např. E_A1).",
    )
    name = models.CharField("Název / označení", max_length=200)
    # Drzi KOD Tridy (InvoiceClassColor.invoice_class). Nazev pole
    # zustava "meter_type" kvuli zpetne kompatibilite dat a starsich
    # prikazu - prejmenovani sloupce by znamenalo migraci a upravu
    # desitek mist bez uzitku.
    meter_type = models.CharField("Třída", max_length=20)
    unit_of_measure = models.CharField(
        "Měrná jednotka", max_length=20, blank=True, default="",
        help_text=(
            "Nech prázdné a doplní se výchozí jednotka Třídy (Nastavení → Třídy). "
            "Dřív tu byla natvrdo „kWh“, takže vodoměr nebo teploměr založený bez "
            "vyplnění jednotky dostal kWh."
        ),
    )
    reading_unit_of_measure = models.CharField(
        "Jednotka odečtu (na displeji)", max_length=20, blank=True,
        help_text=(
            "Jednotka, ve které se odečet fyzicky čte z měřidla - zobrazí se "
            "na stránce Zadávání odečtů. Vyplň jen když se liší od Měrné "
            "jednotky, tedy když je Koeficient jiný než 1 (např. teplo se "
            "čte v kWh, ale vykazuje v GJ). Prázdné = stejná jako Měrná jednotka."
        ),
    )
    coefficient = models.DecimalField(
        "Koeficient (odečet × koef. = spotřeba)", max_digits=12, decimal_places=6, default=Decimal("1"),
        help_text=(
            "Násobitel odečtu pro převod na měrnou jednotku měřidla. Např. teplo "
            "měřené v kWh, ale vykazované v GJ: koeficient = 0,0036 "
            "(1 GJ = 277,778 kWh). Výchozí 1 = beze změny. Poměry mezi kartami "
            "(a tím rozúčtované Kč) se nemění, mění se jen jednotky/čísla."
        ),
    )
    reading_mode = models.CharField(
        "Způsob zadávání odečtů", max_length=20, choices=ReadingMode.choices, default=ReadingMode.STATE,
        help_text=(
            "Většina měřidel hlásí kumulativní Stav (spotřeba se dopočítá jako "
            "rozdíl vůči minulému období). Pokud dodavatel hlásí rovnou Spotřebu "
            "za období (např. hlavní odběrné místo elektro), přepni na tento režim "
            "- pak stačí zadat odečet jen za aktuální období, hodnota se použije přímo."
        ),
    )
    serial_number = models.CharField("Výrobní číslo", max_length=100, blank=True)
    is_virtual = models.BooleanField(
        "Virtuální (vypočtené)", default=False,
        help_text="Spotřeba se nepočítá z odečtů, ale ze vzorce odkazujícího na jiná měřidla (pole Vzorec).",
    )
    formula = models.CharField(
        "Vzorec", max_length=300, blank=True,
        help_text="Pouze pro virtuální měřidla, např. E_A1+E_AB1 (kódy jiných měřidel).",
    )
    weight_unit_label = models.CharField(
        "Co je váhou (u klíčů s tímto měřidlem)", max_length=100, blank=True,
        help_text=(
            "Krátký popis, co hodnota Klíče typu 'Podle váhy' napojeného na "
            "toto měřidlo znamená - např. 'm2', 'počet osob', 'počet "
            "radiátorů'. Typické pro virtuální 'zbytková' měřidla jako "
            "E_SPOL, kde se jejich spotřeba dělí mezi více karet vahou. Jen "
            "informativní (zobrazuje se v adminu a v Kartě klienta), na "
            "samotný výpočet nemá vliv."
        ),
    )
    # Ktere Prostory meridlo meri. Klic na meridle s vahou z plochy pak
    # bere jen plochy Karty pod timhle meridlem - karta s kancelari ve 2.NP
    # (E_AB2) a ve 3.NP (E_AB3) by jinak mela na obou celou svou vymeru.
    # Prazdne = cela plocha Karty (jako drive). Daniel 2026-10-28, smer
    # schvaleny 2026-09-25 ("meridlo vi, ktere plochy obsluhuje").
    plochy = models.ManyToManyField(
        "Unit", blank=True, related_name="meridla", verbose_name="Obsluhované prostory",
        help_text=(
            "Prostory, jejichž spotřebu tohle měřidlo měří (např. E_AB2 = kanceláře "
            "ve 2.NP). Klíče s váhou „Celá plocha“ nebo „Vytápěná plocha“ na tomhle "
            "měřidle pak počítají jen plochy Karty, které sem patří. Nech prázdné, "
            "když měřidlo dělí podle celé plochy Karty (E_SPOL, teplo NJ)."
        ),
    )
    skip_manual_reading = models.BooleanField(
        "Nezadává se v Odečtech", default=False,
        help_text=(
            "Schová měřidlo na obrazovce Zadávání odečtů - správce ho neuvidí "
            "a nebude ho hlásit jako chybějící. Pro měřidla, jejichž hodnota "
            "není fyzický odečet, ale dohodnuté číslo, které se skoro nemění "
            "(T_SPOLECNA = počet osob, T_INDIVIDUALNI = počet radiátorů). "
            "Do výpočtu to nijak nezasahuje: odečty měřidlo dál má a mění se "
            "v administraci. NEPLEŤ si to s „Virtuální“ - to měřidlo z výpočtu "
            "vyřadí, protože virtuální měřidlo bez Vzorce nikdy žádnou "
            "spotřebu nevrátí."
        ),
    )
    display_order = models.PositiveIntegerField(
        "Pořadí při zadávání odečtů", default=0,
        help_text="Určuje pořadí měřidel na obrazovce pro zadávání odečtů. Stejná hodnota (výchozí 0) řadí abecedně podle kódu.",
    )
    supply_point = models.ForeignKey(
        "SupplyPoint", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="member_meters", verbose_name="Odběrné místo",
        help_text=(
            "Pod které odběrné místo (EAN) toto měřidlo fyzicky patří. "
            "Slouží k reconciliaci 'dodáno vs. naměřeno' v přehledu spotřeb. "
            "Nech prázdné u přívodního/fakturačního měřidla samotného odběru "
            "(např. 668_CELKEM) - to se nastavuje na Odběrném místě jako "
            "'Přívodní měřidlo', ne jako jeho vlastní člen."
        ),
    )

    class Meta:
        verbose_name = "Měřidlo"
        verbose_name_plural = "Měřidla"
        ordering = ["site", "meter_type", "code"]
        constraints = [
            # Kod musi byt jedinecny V RAMCI AREALU, ne globalne: stejny
            # kod ve dvou arealech je v poradku (E_SPOL je ve FM i NJ,
            # takovych kodu je 10) a vzorce si meridlo hledaji vzdy
            # v ramci sveho arealu - viz _formula_consumption_for
            # (`Meter.objects.filter(site=self.site, code=token)`).
            # DVA STEJNE KODY V JEDNOM AREALU by ale vzorce rozbily TISE:
            # bere se `.first()`, takze by se pocitalo s nahodnym z nich.
            # Prazdny kod se z omezeni vynechava - je to volitelne pole.
            # Viz konverzace s Danielem 2026-08-20.
            models.UniqueConstraint(
                fields=["site", "code"],
                condition=~models.Q(code=""),
                name="meridlo_kod_jedinecny_v_arealu",
                violation_error_message=(
                    "Měřidlo s tímto kódem už v tomto areálu existuje. "
                    "Kód musí být v rámci areálu jedinečný, jinak by vzorce "
                    "virtuálních měřidel nevěděly, které z nich použít."
                ),
            ),
        ]

    def __str__(self):
        return self.code or self.name

    def save(self, *args, **kwargs):
        """Prazdna Merna jednotka se doplni podle Tridy.

        Pole drive melo natvrdo default="kWh", takze vodomer i teplomer
        zalozeny bez vyplneni jednotky dostal kWh - presne tak vznikl
        W_FM_CELKEM s jednotkou kWh misto m³. Ted se bere vychozi
        jednotka Tridy (InvoiceClassColor.default_unit_of_measure), a to
        i mimo admin (importy, shell). Kdyz Trida vychozi jednotku nema,
        zustane prazdna. Viz konverzace s Danielem 2026-08-19."""
        if not self.unit_of_measure and self.meter_type:
            vychozi = InvoiceClassColor.default_unit_map().get(self.meter_type)
            if vychozi:
                self.unit_of_measure = vychozi
        super().save(*args, **kwargs)

    @property
    def jednotka_odectu(self):
        """Jednotka, kterou spravce vidi u policka pro odecet.

        Odecet se zadava v jednotce z DISPLEJE meridla, kdezto
        `unit_of_measure` je jednotka az PO prepoctu koeficientem
        (u tepla se cte kWh, ale vykazuje GJ pri koef. 0,0036). Na
        strance odectu se proto ukazuje tahle, ne `unit_of_measure` -
        driv tam u vsech meridel tepla svitilo GJ, i kdyz se do nich
        zadavaly kWh. Viz konverzace s Danielem 2026-08-19."""
        return self.reading_unit_of_measure or self.unit_of_measure

    def get_meter_type_display(self):
        """Django tuhle metodu generuje samo jen u poli s choices= - to uz
        pole nema (zivy seznam Trid je v InvoiceClassColor), takze ji
        dodavame rucne, stejne jako u ServicePoolItem.
        get_invoice_class_display. Bez ni padala stranka odectu
        (meters/views.py) i sestava Neprirazena meridla na
        AttributeError - viz konverzace s Danielem 2026-08-19."""
        return InvoiceClassColor.label_map().get(self.meter_type, self.meter_type)

    def consumption_for(self, period, readings_cache=None):
        """`readings_cache`: volitelny dict {(meter_id, period_id):
        MeterReading} pro hromadne predem nactene odecty (viz
        billing/engine.py calculate_period) - misto dvou samostatnych
        DB dotazu (aktualni + predchozi obdobi) na KAZDE meridlo se
        pouzije uz nacteny objekt z pameti. Bez cache (vychozi, vsechny
        ostatni volajici - admin, reporty, diagnosticke prikazy) se
        chova uplne stejne jako drive.

        Vysledek REALNEHO meridla se nasobi polem `coefficient` (prevod
        odectu na merenou jednotku, napr. teplo kWh -> GJ koeficient 0,0036).
        U virtualniho meridla se koeficient neuplatnuje - jeho slozky uz
        maji svuj koeficient zapocitany. Pomery mezi meridly se koeficientem
        (stejnym pro celou tridu) nemeni, takze rozuctovane Kc zustavaji."""
        if self.is_virtual:
            return self._formula_consumption_for(period, readings_cache=readings_cache)
        raw = self._raw_meter_consumption(period, readings_cache=readings_cache)
        if raw is None:
            return None
        return raw * (self.coefficient if self.coefficient is not None else Decimal("1"))

    @property
    def plocha_z_prostoru(self):
        """True u pseudomeridla, ktere misto odectu secte vytapenou plochu
        Prostoru arealu (ReadingMode.VYTAPENA_*)."""
        return self.reading_mode in (self.ReadingMode.VYTAPENA_SPOLECNA, self.ReadingMode.VYTAPENA_OSTATNI)

    def id_obsluhovanych_ploch(self):
        """Mnozina id Obsluhovanych prostor (z prefetch, kdyz je)."""
        if not hasattr(self, "_rx_id_ploch"):
            if self.pk is None:
                self._rx_id_ploch = set()
            elif "plochy" in getattr(self, "_prefetched_objects_cache", {}):
                self._rx_id_ploch = {u.pk for u in self.plochy.all()}
            else:
                self._rx_id_ploch = set(self.plochy.values_list("pk", flat=True))
        return self._rx_id_ploch

    def vytapena_plocha_prostoru(self):
        """Soucet vytapenych m2 Prostoru arealu - spolecnych, nebo ostatnich
        podle rezimu. Vytapena plocha zadana na Prostoru ma prednost pred
        celou vymerou (stejne jako CardUnit.vytapena_plocha)."""
        spolecne = self.reading_mode == self.ReadingMode.VYTAPENA_SPOLECNA
        return sum(
            (u.heated_area_m2 if u.heated_area_m2 is not None else u.area_m2) or Decimal("0")
            for u in Unit.objects.filter(site_id=self.site_id, is_heated=True, is_common=spolecne)
        )

    def _raw_meter_consumption(self, period, readings_cache=None):
        """Surova spotreba realneho meridla z odectu, JESTE bez koeficientu -
        bud primo zadana Spotreba (reading_mode CONSUMPTION), nebo rozdil
        stavu (vc. vymeny meridla pres reset_from_value). Viz consumption_for."""
        if self.plocha_z_prostoru:
            return self.vytapena_plocha_prostoru()
        if readings_cache is not None:
            current = readings_cache.get((self.id, period.id))
        else:
            current = self.readings.filter(period=period).first()
        if current is None:
            return None

        if self.reading_mode == self.ReadingMode.CONSUMPTION:
            # Dodavatel hlasi rovnou spotrebu za obdobi - zadana hodnota
            # se pouzije primo, neni potreba znat predchozi obdobi.
            return current.value

        if current.reset_from_value is not None:
            # Vymena meridla - stary a novy pristroj nejsou kontinualni,
            # spotreba se pocita od pocatecniho stavu noveho meridla, ne
            # od minuleho odectu (ktery patril jeste staremu pristroji).
            return current.value - current.reset_from_value

        prev_period = period.previous_period()
        if prev_period is None:
            return None
        if readings_cache is not None:
            previous = readings_cache.get((self.id, prev_period.id))
        else:
            previous = self.readings.filter(period=prev_period).first()
        if previous is None:
            return None
        return current.value - previous.value

    def _formula_tokens(self):
        """Rozparsuje pole Vzorec na seznam (meridlo, znamenko) dvojic -
        sdileno mezi _formula_consumption_for (vypocet) a consumption_leaves
        (zobrazeni rozpadu na jednotliva realna meridla v auditovaci
        tabulce, viz billing/key_detail.py)."""
        if not self.formula:
            return []
        tokens = re.findall(r"[+-]?[^+-]+", self.formula)
        result = []
        for raw_token in tokens:
            token = raw_token.strip()
            sign = 1
            if token.startswith("-"):
                sign = -1
                token = token[1:].strip()
            elif token.startswith("+"):
                token = token[1:].strip()
            if not token:
                continue
            meter = Meter.objects.filter(site=self.site, code=token).first()
            if meter is None:
                continue
            result.append((meter, sign))
        return result

    def _formula_consumption_for(self, period, readings_cache=None):
        """Vyhodnoti pole Vzorec, napr. '668NT+668VT' - secte/odecte
        spotrebu jinych mericí stejneho arealu podle jejich kodu.

        DULEZITE: kazdy clen vzorce vstupuje svou VLASTNI spotrebou
        (surovy odecet minus jeho prime samostatne merene podprostory),
        NE surovym odectem - viz _consumption_net_of_children. U meridla
        bez deti je to totez co surovy odecet (napr. 668NT/668VT), takze
        proste vzorce se chovaji beze zmeny. U master meridla to ale
        zabrani dvojimu zapocteni: E_SPOL = E_A7+E_A8+E_A9+D_VS, kde E_A7
        je master pro E_A1..E_A6 (samostatne uctovane najemniky) - do
        spolecne spotreby ma vstoupit jen zbytek E_A7 (~473), ne cely
        surovy odecet vc. najemniku (1214). Viz konverzace s Danielem
        2026-08-13 a stejny princip v core/admin.py report_spotreby_view."""
        total = None
        for meter, sign in self._formula_tokens():
            value = meter._consumption_net_of_children(period, readings_cache=readings_cache)
            if value is None:
                continue
            signed_value = sign * value
            total = signed_value if total is None else total + signed_value
        return total

    def _consumption_net_of_children(self, period, readings_cache=None):
        """Spotreba meridla ocistena o jeho prime podruzne meridla - pro
        pouziti jako clen ve Vzorci virtualniho meridla (napr. E_SPOL).
        Surovy odecet minus SUROVA spotreba primych deti (Meter.children).

        Odecita se SUROVA spotreba primeho ditete (child.consumption_for),
        NE jeho uz zredukovana vlastni hodnota - u vicevrstve hierarchie
        (A7 -> A4 -> A4KLIMA) to spravne teleskopuje k tomu, ze soucet
        vsech vlastnich hodnot v podstromu == surovy odecet korene, takze
        se zadna spotreba nezapocita dvakrat ani nevytrati. Stejna logika
        jako owned_consumption v core/admin.py report_spotreby_view a
        _owned_consumption v billing/engine.py (tam se ale odecitaji jen
        deti fakturovane na TEZE polozce; tady, uvnitr vzorce, se odecitaji
        vsechny prime deti - shodne s reportem, ktery ma overit fyzicky
        strom). Viz konverzace s Danielem 2026-08-13.

        Virtualni clen pocita svou spotrebu uz ze sveho vlastniho Vzorce
        (ktery si sve deti resi sam) - fyzickou master/podruzne hierarchii
        maji jen realna meridla, takze u nej se nic neodecita."""
        if self.is_virtual:
            return self._formula_consumption_for(period, readings_cache=readings_cache)
        raw = self.consumption_for(period, readings_cache=readings_cache)
        if raw is None:
            return None
        deduction = Decimal("0")
        for child in self.children.all():
            child_consumption = child.consumption_for(period, readings_cache=readings_cache)
            if child_consumption is not None:
                deduction += child_consumption
        # Spotreba nikdy nesmi jit do zaporu - kdyz podruzna meridla
        # namerila vic nez nadrazene (proměření, ruzne dny odectu, vadne
        # meridlo), orizne se na nulu. Rozdil se rozpusti do celku:
        # rozdeluje se NAKLAD v Kc, ne kWh, takze celkova castka zustava
        # a ostatnim se jen nepatrne zmeni podil. Viz konverzace
        # s Danielem 2026-08-17 (E_D1 18 kWh vs bojler 22 kWh).
        return max(raw - deduction, Decimal("0"))

    def consumption_leaves(self, sign=1):
        """Rekurzivne rozbali virtualni meridlo (vcetne vnorenych vzorcu) az
        na (realne_meridlo, znamenko) dvojice - realne meridlo vrati samo
        sebe. Pouziva se jen pro zobrazeni rozpadu spotreby na jednotliva
        fyzicka meridla v auditovaci tabulce (billing/key_detail.py), na
        skutecny vypocet (consumption_for) nema vliv."""
        if not self.is_virtual:
            return [(self, sign)]
        leaves = []
        for sub_meter, sub_sign in self._formula_tokens():
            leaves.extend(sub_meter.consumption_leaves(sign=sign * sub_sign))
        return leaves


class SupplyPoint(models.Model):
    """Odberne misto / EAN - fyzicky pripojny bod dodavky energie (napr.
    "EAN 668" nebo "Hlavni odber elektro FM"). Pod jedno odberne misto
    spada vic podruznych meridel (Meter.supply_point / related_name
    member_meters). "Privod" (main_meter) je meridlo, jehoz spotreba =
    kolik do odberneho mista celkem doslo od dodavatele (napr. virtualni
    668_CELKEM = 668NT+668VT); muze zustat prazdny, kdyz se dodane
    mnozstvi bere jen z faktury a zadne hlavni meridlo neexistuje (napr.
    "Hlavni odber elektro FM"). Slouzi k reconciliaci v prehledu spotreb:
    dodano (main_meter) vs. soucet vlastnich spotreb clenskych meridel =
    ztraty/nezmereno. Viz konverzace s Danielem 2026-08-12."""
    site = models.ForeignKey(
        Site, on_delete=models.CASCADE, related_name="supply_points", verbose_name="Areál"
    )
    name = models.CharField(
        "Název", max_length=200,
        help_text="Např. 'EAN 668' nebo 'Hlavní odběr elektro FM'.",
    )
    code = models.CharField("Kód / EAN", max_length=50, blank=True)
    # Stejne jako u Meter.meter_type - drzi KOD Tridy. Vychozi hodnota je
    # napsana primo, protoze ServicePoolItem.InvoiceClass je definovana az
    # nize v souboru (nelze na ni tady odkazat).
    meter_type = models.CharField(
        "Třída", max_length=20, default="elektro",
    )
    main_meter = models.ForeignKey(
        Meter, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="supplies_as_main", verbose_name="Přívodní měřidlo (dodaná spotřeba)",
        help_text=(
            "Měřidlo, jehož spotřeba = kolik do odběrného místa celkem "
            "došlo od dodavatele (např. 668_CELKEM). Nech prázdné, pokud "
            "se dodané množství bere jen z faktury a žádné hlavní měřidlo "
            "neexistuje."
        ),
    )
    legal_loss_pct = models.DecimalField(
        "Zákonná ztráta %", max_digits=5, decimal_places=2, default=Decimal("0"),
        help_text=(
            "Zákonná (systémová) ztráta, kterou dodavatel účtuje navíc - "
            "typicky 4 % u velkoodběru. Faktura už ztrátu obsahuje "
            "(dodavatel k reálně dodanému připočítá tato %), takže reálně "
            "dodané = faktura / (1 + %/100); do vyúčtování se klientům ztráta "
            "vrací. Co zůstane po odečtení této i naměřené spotřeby jsou "
            "skutečné ztráty (proměření / pozdní odečet). 0 = nepoužít "
            "(např. EAN 668, kde čteme vlastní měřidla)."
        ),
    )
    cost_item = models.ForeignKey(
        "ServicePoolItem", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="supplies_as_cost_source", verbose_name="Náklad (faktura) tohoto odběru",
        help_text=(
            "Položka zásobníku, na které se za tenhle odběr účtuje. Použije "
            "se dvakrát: v Přehledu spotřeb se její Fakturované množství "
            "porovná s tím, co naměřilo Přívodní měřidlo, a u odběrů BEZ "
            "vlastního odečtu (přívodní měřidlo v režimu „spotřeba“) se jím "
            "měřidlo rovnou naplní akcí „Dotáhnout fakturovaná množství“ "
            "u Období. Do měřidla, které se odečítá ručně (režim „stav“), "
            "se nikdy nezapisuje - přepsalo by správcův odečet. "
            "Hádat položku podle areálu a třídy nejde: teplo NJ má dvě "
            "(pelety a záložní elektrokotel) a u vody by se do toho "
            "připletly srážkové vody, které v jednotkách nesou m² plochy, "
            "ne m³."
        ),
    )
    supplier = models.CharField(
        "Dodavatel", max_length=100, blank=True,
        help_text=(
            "Kdo za tenhle odběr fakturuje (např. TEDOM, VEOLIA, SMVAK). "
            "Nově založený Náklad položky z pole „Náklad (faktura) tohoto "
            "odběru“ ho převezme do „Dodavatel / zdroj“ sám."
        ),
    )
    note = models.CharField("Poznámka", max_length=300, blank=True)

    class Meta:
        verbose_name = "Odběrné místo"
        verbose_name_plural = "Odběrná místa"
        ordering = ["site", "meter_type", "name"]

    def __str__(self):
        return self.name

    def get_meter_type_display(self):
        """Stejny duvod jako u Meter.get_meter_type_display - pole uz nema
        choices=. Zatim to nikdo nevola, ale je to stejna mina: u Meter
        prave takove volani shodilo stranku odectu."""
        return InvoiceClassColor.label_map().get(self.meter_type, self.meter_type)


class MeterReading(models.Model):
    meter = models.ForeignKey(Meter, on_delete=models.CASCADE, related_name="readings", verbose_name="Měřidlo")
    period = models.ForeignKey(Period, on_delete=models.CASCADE, related_name="readings", verbose_name="Období")
    reading_date = models.DateField("Datum odečtu")
    value = models.DecimalField(
        "Stav / spotřeba", max_digits=14, decimal_places=3,
        help_text="Podle nastavení měřidla: buď kumulativní stav, nebo rovnou spotřeba za období.",
    )
    note = models.CharField("Poznámka", max_length=300, blank=True)
    confirmed_warning = models.CharField(
        "Potvrzené varování", max_length=300, blank=True,
        help_text=(
            "Když Zadávání odečtů hlásilo nevěrohodnou spotřebu a správce ji "
            "přesto potvrdil, zůstane tu důvod, který systém ukázal. Slouží "
            "ke kontrole po kole odečtů - potvrzené varování je přesně to, "
            "co má admin projít. Vyplňuje se samo, ručně se nezadává; při "
            "opravě hodnoty na věrohodnou se smaže."
        ),
    )
    created_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="zapsane_odecty", verbose_name="Zadal",
        help_text=(
            "Kdo stav odečetl a zapsal. Vyplní se samo při zápisu z "
            "Odečtů i z administrace; u odečtů z importu a u starších "
            "záznamů zůstává prázdné."
        ),
    )
    photo = models.ImageField(
        "Foto odečtu", upload_to="odecty/%Y/%m/", null=True, blank=True,
        storage=R2MediaStorage(),
    )
    reset_from_value = models.DecimalField(
        "Počáteční stav (výměna měřidla)", max_digits=14, decimal_places=3, null=True, blank=True,
        help_text=(
            "Vyplnit jen při výměně měřidla za nové - stav v poli 'Stav / "
            "spotřeba' pak patří novému přístroji a spotřeba se počítá od "
            "tohoto počátečního stavu (obvykle 0), ne od minulého odečtu "
            "starého měřidla. Viz Meter.consumption_for."
        ),
    )

    class Meta:
        verbose_name = "Odečet měřidla"
        verbose_name_plural = "Odečty měřidel"
        unique_together = ("meter", "period")
        ordering = ["-period", "meter"]

    def __str__(self):
        return f"{self.meter} – {self.period}: {self.value}"

    _tracked_fields = ("period_id", "reading_date", "value", "note", "reset_from_value")

    def clean(self):
        if self.period_id and self.period.status == Period.Status.CLOSED and self._reading_data_changed():
            raise ValidationError("Období je uzavřené, odečet nejde přidat ani upravit.")

    def _reading_data_changed(self):
        """True pro novy odecet nebo pokud se u existujiciho zmenil nektery
        z udaju o odectu samotnem. Bez tohohle by se saved formulare s
        MeterReadingInline (napr. jen oprava nazvu Meridla) nesly ulozit,
        jakmile ma mericlo aspon jeden odecet ve zminulem uzavrenem obdobi -
        Django validuje pri ukladani vsechny radky inline, i nezmenene."""
        if not self.pk:
            return True
        original = MeterReading.objects.filter(pk=self.pk).values(*self._tracked_fields).first()
        if original is None:
            return True
        return any(original[field] != getattr(self, field) for field in self._tracked_fields)

    def save(self, *args, **kwargs):
        self.clean()
        if self.photo and not self.photo._committed:
            self.photo = zmensit_fotku(self.photo.file)
        super().save(*args, **kwargs)


class ReadingsClosure(models.Model):
    """Uzavreni odectu za jedno Obdobi a jeden Areal.

    Spravce tim rekne "mam hotovo" - odecty v tom arealu uz na obrazovce
    zadavani nejdou menit a admin vidi, ze se na ne muze spolehnout.
    NENI to totez co uzavreni Obdobi (Period.status): to zamyka i naklady
    a vyuctovani a dela ho admin. Tohle je jen o odectech.

    Zamek plati na obrazovku spravce, ne na admin - admin musi mit moznost
    opravit prehmat i potom (typicky prave po nem, kdyz si stavu vsimne).
    Odemyka se smazanim zaznamu.

    Granularita je areal + obdobi, protoze odecty chodi po arealech: FM
    muze byt hotove, kdyz se v NJ jeste obchazi. Daniel 2026-09-01.
    """

    period = models.ForeignKey(
        "Period", on_delete=models.CASCADE, related_name="readings_closures",
        verbose_name="Období",
    )
    site = models.ForeignKey(
        "Site", on_delete=models.CASCADE, related_name="readings_closures",
        verbose_name="Areál",
    )
    closed_at = models.DateTimeField("Uzavřeno", auto_now_add=True)
    closed_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="readings_closures", verbose_name="Uzavřel",
    )
    note = models.CharField("Poznámka", max_length=300, blank=True)

    class Meta:
        verbose_name = "Uzavření odečtů"
        verbose_name_plural = "Uzavření odečtů"
        ordering = ["-period__year", "-period__month", "site__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["period", "site"], name="jedno_uzavreni_odectu_na_areal_a_obdobi"
            )
        ]

    def __str__(self):
        return f"{self.site} – {self.period}"


class ServicePoolItem(models.Model):
    class InvoiceClass(models.TextChoices):
        """Ponecháno jako zdroj výchozí hodnoty pole a kvůli starším
        jednorázovým příkazům - živý seznam Tříd je v InvoiceClassColor
        (Nastavení -> Třídy), takže tenhle výčet už neurčuje povolené
        volby ani popisky."""
        ELECTRICITY = "elektro", "Elektřina"
        WATER = "voda", "Voda"
        HEAT = "teplo", "Teplo"
        OTHER = "ostatni", "Ostatní"

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="service_items", verbose_name="Areál")
    unit = models.ForeignKey(
        Unit, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="service_items", verbose_name="Prostor"
    )
    meter = models.ForeignKey(
        Meter, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="service_items", verbose_name="Měřidlo"
    )
    name = models.CharField("Název", max_length=200)
    invoice_class = models.CharField(
        "Třída", max_length=20, default=InvoiceClass.OTHER
    )
    default_allocation_type = models.CharField(
        "Výchozí typ rozpočtu", max_length=20, choices=ALLOCATION_TYPE_CHOICES, blank=True,
        help_text="Předvyplní se při založení nového klíče na kartě klienta pro tuto položku.",
    )
    default_amount_czk = models.DecimalField(
        "Výchozí měsíční částka (Kč)", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text=(
            "Použije se při výpočtu rozúčtování pro období, pro které není "
            "zadaný žádný Náklad za období (CostEntry) - typicky pro služby "
            "s neměnnou paušální cenou (ostraha, internet...), aby se nemusela "
            "částka zadávat každý měsíc ručně. Pokud je pro dané období CostEntry "
            "zadaný, má vždy přednost před touto výchozí částkou."
        ),
    )
    class ZadaniNakladu(models.TextChoices):
        CASTKA = "castka", "Jen částku (Kč)"
        MNOZSTVI = "mnozstvi", "Jen množství – Kč se dopočítá z Ceníku"
        OBOJI = "oboji", "Množství i částku z faktury"

    cost_input = models.CharField(
        "Jak se zadává náklad", max_length=20,
        choices=ZadaniNakladu.choices, default=ZadaniNakladu.CASTKA,
        help_text=(
            "Řídí, která pole jde u Nákladu za období vyplnit - ostatní se "
            "zamknou.\n"
            "• Jen částku: služby fakturované rovnou částkou (ostraha, úklid, "
            "revize, srážkové vody).\n"
            "• Jen množství: odběry se sjednanou cenou platnou celé období "
            "(vodné/stočné, pelety) - zadá se jen množství a Kč se dopočítají "
            "z Ceníku.\n"
            "• Množství i částku: odběry, kde faktura uvádí obojí a cena se "
            "mění po měsících (elektřina, teplo)."
        ),
    )
    cenik_prodejni = models.BooleanField(
        "Ceník = prodejní cena za m²", default=False,
        help_text=(
            "Zapni u položek, kde Ceník neříká, kolik stojí jednotka nákladu, ale "
            "kolik účtujeme klientům za m² plochy (srážkové vody: náklad 62,48 Kč/m³ "
            "vody, klientům 55 Kč/m²/rok). Cena z Ceníku se pak na Náklad nikdy "
            "nepoužije - cena za jednotku nákladu se zadává přímo na Nákladu "
            "a předvyplní se z minulého měsíce."
        ),
    )
    weight_unit_label = models.CharField(
        "Co je váhou (u klíčů bez měřidla)", max_length=100, blank=True,
        help_text=(
            "Krátký popis, co hodnota Klíče typu 'Podle váhy' na téhle "
            "položce znamená - např. 'm2', 'počet osob'. Použije se jen "
            "u klíčů BEZ vlastního napojeného měřidla (ty mají přednost "
            "Meter.weight_unit_label - jedna položka může mít víc "
            "různých vážených skupin s různým významem váhy, např. "
            "'hlavní odběr elektro FM'). Jen informativní, na samotný "
            "výpočet nemá vliv."
        ),
    )
    pausal_tridy = models.BooleanField(
        "Paušál za celou Třídu", default=False,
        help_text=(
            "Položka nemá vlastní náklad - drží jen paušál, který klient platí za "
            "všechny položky své Třídy dohromady (např. paušál za ostatní služby: "
            "úklid, odpad, sníh...). Report Paušální klienti pak porovná tenhle "
            "paušál se skutečnými náklady celé Třídy. Nastav i Výchozí částku 0 Kč, "
            "jinak se položka bez nákladu v rozúčtování přeskočí."
        ),
    )

    class Meta:
        verbose_name = "Položka zásobníku služeb"
        verbose_name_plural = "Zásobník služeb"
        ordering = ["site", "invoice_class", "name"]

    def __str__(self):
        return f"{self.name} ({self.site})"

    def get_invoice_class_display(self):
        """Django tuhle metodu generuje samo jen u poli s choices= - to uz
        pole nema (zivy seznam Trid je v InvoiceClassColor), takze ji
        dodavame rucne, aby vsechna volani dal fungovala a zaroven
        respektovala prejmenovani Tridy v adminu."""
        return InvoiceClassColor.label_map().get(self.invoice_class, self.invoice_class)


class InvoiceClassColor(models.Model):
    """Trida (Elektrina/Voda/Teplo/Ostatni/Najemne) - JEDINY seznam, do
    ktereho se radi jak polozky zasobniku sluzeb, tak Meridla a Odberna
    mista. Drive byly dva nezavisle vycty: Meter.MeterType (Typ meridla, uz zrusen)
    a ServicePoolItem.InvoiceClass (Trida) - vznikly v jine dobe pro jiny
    ucel a nikdy se nesjednotily, i kdyz slo temer o totez (lisil se jen
    "Plyn" bez vlastni tridy a "Nájemné" bez meridel). Daniel na tu
    duplicitu upozornil 2026-08-18 a Typy meridel jsme zrusili uplne -
    meridlo si vybira primo Tridu.

    Radky jdou v adminu pridavat, prejmenovat i mazat (viz
    core/admin.py InvoiceClassColorAdmin). Kod (invoice_class) je jen
    interni odkaz - Polozky/Meridla/Odberna mista na nej odkazuji
    obycejnym textem (neni to FK), proto se po zalozeni needituje."""
    invoice_class = models.CharField(
        "Kód", max_length=20, unique=True,
        help_text="Interní kód - odkazují na něj Položky, Měřidla i Odběrná místa. Needitovatelný po založení.",
    )
    label = models.CharField(
        "Název", max_length=50, blank=True,
        help_text="Jak se Třída zobrazuje v adminu. Prázdné = použije se Kód.",
    )
    default_unit_of_measure = models.CharField(
        "Výchozí měrná jednotka", max_length=20, blank=True,
        help_text="Např. kWh, m³, GJ. Použije se v přehledu spotřeb u měřidel bez vlastní jednotky.",
    )
    sort_order = models.PositiveIntegerField(
        "Pořadí", default=0,
        help_text="Určuje pořadí Tříd v sestavách a nabídkách.",
    )
    color_light = models.CharField(
        "Barva pozadí (světlý motiv)", max_length=7, default="#f3f4f6",
        help_text="Formát #rrggbb.",
    )
    color_dark = models.CharField(
        "Barva pozadí (tmavý motiv)", max_length=7, default="#1f2937",
        help_text="Formát #rrggbb.",
    )
    # Barva TEXTU se pouziva v seznamech, kde by cele barevne pozadi radku
    # bylo prilis (Měřidla, Odběrná místa, Odečty, Ceníky, Náklady) -
    # obarvi se jen kod/nazev. Dve varianty, protoze jeden odstin necte
    # dobre v obou motivech: na bilem pozadi je potreba tmavsi, na tmavem
    # svetlejsi. Viz konverzace s Danielem 2026-08-16.
    text_color_light = models.CharField(
        "Barva textu (světlý motiv)", max_length=7, default="#374151",
        help_text="Formát #rrggbb. Použije se v seznamech Měřidla, Odečty, Ceníky…",
    )
    text_color_dark = models.CharField(
        "Barva textu (tmavý motiv)", max_length=7, default="#d1d5db",
        help_text="Formát #rrggbb.",
    )
    deduct_fixed_from_pool = models.BooleanField(
        "Odečítat paušály z celkového nákladu", default=True,
        help_text=(
            "Zapnuto: paušály (Pevná částka / Dle výměry) se nejdřív odečtou "
            "z nákladu a mezi ostatní se dělí jen zbytek - klienti s měřidlem "
            "tak platí méně. Vypnuto: paušály jdou navíc a celý náklad se dělí "
            "mezi ostatní, jako to dělal starý systém. Platí pro celou třídu; "
            "jednotlivý klíč může odečítání vypnout i tak, zapnout ale ne."
        ),
    )
    ztraty_do_jednotek = models.BooleanField(
        "Ztráty rozpouštět do jednotek", default=False,
        help_text=(
            "Jen jak se rozdíl mezi fakturovaným a naměřeným množstvím "
            "(ztráty, společné prostory) UKÁŽE ve vyúčtování - částky klientům "
            "jsou v obou případech stejné. Vypnuto (výchozí): naměřené jednotky "
            "× upravená cena (náklad ÷ naměřené). Zapnuto: jednotky navýšené "
            "o podíl na rozdílu × cena z faktury dodavatele."
        ),
    )
    kladne_ztraty_pronajimateli = models.BooleanField(
        "Kladné ztráty si nechává pronajímatel", default=False,
        help_text=(
            "Kladná ztráta = naše podružná měřidla naměřila VÍC, než fakturoval "
            "dodavatel. Vypnuto (výchozí): rozdělí se celá faktura mezi naměřené "
            "podíly, cena za jednotku klesne a rozdíl je bonusem nájemců. "
            "Zapnuto: nájemce platí své naměřené jednotky × cenu z faktury "
            "(částka ÷ fakturované množství) a přebytek zůstává pronajímateli "
            "jako výnos. Záporných ztrát (naměřili jsme míň) se netýká."
        ),
    )
    ma_sekci_klicu = models.BooleanField(
        "Vlastní sekce v Kartě klienta a na Ploše", default=True,
        help_text=(
            "Zapnuto: Třída má v Kartě klienta vlastní sekci Klíčů a na Ploše "
            "sekci Výchozích služeb. Vypni u Tříd, které se nerozúčtovávají "
            "klíči - typicky Nájemné, to se zadává v sekci Plochy a nájemné."
        ),
    )

    class Meta:
        verbose_name = "Třída"
        verbose_name_plural = "Třídy"
        ordering = ["sort_order", "invoice_class"]

    @classmethod
    def deduct_fixed_map(cls):
        """{invoice_class: bool} - jestli se u te tridy maji pausaly odecitat
        z celkoveho nakladu. Trida, ktera v tabulce neni, se chova jako
        zapnuta (puvodni chovani). Viz konverzace s Danielem 2026-08-16."""
        return dict(cls.objects.values_list("invoice_class", "deduct_fixed_from_pool"))

    @classmethod
    def ztraty_do_jednotek_map(cls):
        """{invoice_class: bool} - jestli se ztraty ve vyuctovani ukazuji
        v jednotkach (zapnuto) nebo v cene (vypnuto, vychozi). Jen
        zobrazeni, castky se nemeni. Viz billing/zobrazeni_ztrat.py."""
        return dict(cls.objects.values_list("invoice_class", "ztraty_do_jednotek"))

    @classmethod
    def kladne_ztraty_map(cls):
        """{invoice_class: bool} - jestli si u te tridy prebytek z kladne
        ztraty (namereno vic, nez fakturovano) nechava pronajimatel. Drive
        jeden globalni prepinac v Nastaveni rozuctovani, Daniel 2026-11-18:
        u elektriny ne, u vody ano - proto po Tridach."""
        return dict(cls.objects.values_list("invoice_class", "kladne_ztraty_pronajimateli"))

    @classmethod
    def choices(cls):
        """[(kod, nazev)] ve zvolenem poradi - nahrazuje drive napevno
        zapsany ServicePoolItem.InvoiceClass.choices vsude, kde se staví
        nabidky a skupiny sestav."""
        return [
            (code, label or code)
            for code, label in cls.objects.values_list("invoice_class", "label")
        ]

    @classmethod
    def se_sekci(cls):
        """Tridy, ktere maji mit vlastni inline sekci - z nich se generuji
        sekce Klicu v Karte klienta a Vychozich sluzeb na Plose (viz
        core/admin.py sekce_klicu/sekce_sluzeb). Poradi je dane Meta.ordering,
        aby bylo deterministicke."""
        return list(cls.objects.filter(ma_sekci_klicu=True))

    @classmethod
    def label_map(cls):
        """{kod: nazev} - pro zobrazeni Tridy tam, kde je po ruce jen kod."""
        return {code: (label or code) for code, label in cls.objects.values_list("invoice_class", "label")}

    @classmethod
    def default_unit_map(cls):
        """{kod: vychozi jednotka} - fallback jednotky v prehledu spotreb."""
        return dict(
            cls.objects.exclude(default_unit_of_measure="")
            .values_list("invoice_class", "default_unit_of_measure")
        )

    @classmethod
    def css_class_for(cls, invoice_class):
        """Nazev CSS tridy, kterou generuje core.views.class_colors_css."""
        return f"rx-class-{invoice_class}" if invoice_class else ""

    @classmethod
    def css_class_for_meter_type(cls, meter_type):
        """Meridlo uz drzi primo kod Tridy (drive samostatny Typ meridla,
        ktery se na Tridu teprve mapoval) - zustava jako tenka obalka,
        aby se nemusela prepisovat vsechna volani v adminu."""
        return cls.css_class_for(meter_type)

    def __str__(self):
        return self.label or self.invoice_class


class CardOccupant(models.Model):
    """Spolubydlici - dalsi osoba, ktera byt uziva vedle najemce.

    Byt casto uziva vic lidi a kdyz nejsou manzele, maji ruzna prijmeni.
    Platcem je vzdy JEDEN klient (ten, kdo ma najem a komu se fakturuje) -
    druhy klient na stejnou plochu by znamenal dve aktivni karty na jednu
    Plochu, coz aplikace hlasi jako konflikt (report "Plochy s více
    klienty"). Spolubydlici proto neni samostatny Klient, jen zapsana
    osoba u Karty.

    Zamerne jen jmeno a poznamka - zadne IČO, adresa ani fakturacni
    udaje; ty ma najemce. Na rozuctovani zatim nema vliv: vaha "počet
    osob" se u klicu porad zadava rucne. Az bude potreba, jde pocet
    osob z tohohle seznamu dopocitat. Viz konverzace s Danielem
    2026-08-19.
    """

    card = models.ForeignKey(
        ClientCard, on_delete=models.CASCADE, related_name="occupants",
        verbose_name="Karta klienta",
    )
    name = models.CharField("Jméno", max_length=200)
    note = models.CharField(
        "Poznámka", max_length=200, blank=True,
        help_text="Např. vztah k nájemci nebo od kdy v bytě bydlí.",
    )

    class Meta:
        verbose_name = "Spolubydlící"
        verbose_name_plural = "Spolubydlící"
        ordering = ["name"]

    def __str__(self):
        return self.name


class AllocationKey(models.Model):
    class AllocationType(models.TextChoices):
        # "Podle vahy" je jeden typ. Jestli se vaha aplikuje na spotrebu
        # konkretniho meridla, nebo na zbytek polozky zasobniku, rozhoduje
        # to, jestli je na Klici vyplnene Meridlo - presne tak to dela
        # i vypocet (billing/engine.py _consumption_shares, ktery typ
        # vubec nezkouma). Dva typy pro jednu vec jen matly.
        # Viz Daniel 2026-09-01.
        WEIGHTED_COUNT = "weighted_count", "Podle váhy"
        FIXED_AMOUNT = "fixed_amount", "Pevná částka"
        AREA_PRICE = "area_price", "Dle výměry (m²)"


    client_card = models.ForeignKey(
        ClientCard, on_delete=models.CASCADE, related_name="allocation_keys", verbose_name="Karta klienta"
    )
    service_item = models.ForeignKey(
        ServicePoolItem, on_delete=models.CASCADE, related_name="allocation_keys", verbose_name="Položka zásobníku"
    )
    allocation_type = models.CharField(
        "Typ rozpočtu", max_length=20, choices=AllocationType.choices,
        help_text=(
            "O způsobu dělení u „Podle váhy“ rozhoduje Měřidlo níže, ne typ. "
            "S vyplněným Měřidlem se z položky nejdřív vyřízne skutečná "
            "spotřeba toho měřidla a teprve ta se rozdělí – mezi karty, "
            "které měřidlo sdílejí, poměrem podle Hodnoty (m², osoby, kusy). "
            "Když je na měřidle karta sama, dostane celou jeho spotřebu. "
            "Bez Měřidla se náklad položky dělí rovnou podle Hodnoty, bez "
            "ohledu na to, kolik se kde skutečně naměřilo."
        ),
    )
    value = models.DecimalField(
        "Hodnota", max_digits=12, decimal_places=4, null=True, blank=True,
        help_text=(
            "Význam závisí na typu: u 'Pevná částka' jde o hotovou Kč částku/měsíc, "
            "u 'Dle výměry (m2)' jde o výměru v m2 (cena/m2/rok se bere z Ceníku "
            "položky pro dané období), u „Podle váhy“ S MĚŘIDLEM se použije jen pokud "
            "stejné měřidlo sdílí více karet - pak jde o váhu pro rozdělení jeho "
            "spotřeby mezi ně (u jedné karty na měřidlo se nepoužije, dostane celou "
            "spotřebu). U „Podle váhy“ BEZ MĚŘIDLA jde o libovolné relativní číslo vyjadřující "
            "podíl na společném nákladu (m2, počet osob, počet kusů, radiátorů "
            "apod. - jednotka záleží na tom, jak položka danou spotřebu/náklad "
            "rozpočítává) - systém ho vždy normalizuje tak, aby součet všech karet "
            "dal dohromady 100 %, stačí tedy zadat správný POMĚR mezi kartami."
        ),
    )
    class ZdrojVahy(models.TextChoices):
        HODNOTA = "", "Hodnota zadaná ručně"
        PLOCHA = "plocha", "Celá plocha karty (m²)"
        VYTAPENA = "vytapena", "Vytápěná plocha karty (m²)"
        OSOBY = "osoby", "Počet osob z karty"
        OSOBY_TUV = "osoby_tuv", "Počet osob pro TUV z karty"

    weight_source = models.CharField(
        "Odkud brát váhu", max_length=20, blank=True,
        choices=ZdrojVahy.choices, default=ZdrojVahy.HODNOTA,
        help_text=(
            "Místo pevné Hodnoty se váha spočítá z Ploch téhle Karty a "
            "přepočítá se sama při každém rozúčtování - nerozejde se, když "
            "se plocha přidá, ubere nebo se opraví výměra. „Celá plocha“ je "
            "pro služby placené podle velikosti pronajatého (ostraha, odvoz "
            "odpadu, úklid sněhu), „Vytápěná plocha“ pro teplo, „Počet osob“ "
            "(z pole na Kartě) pro vodu, teplou vodu a úklid. Když má "
            "karta na jedné položce takových klíčů víc, váha se započítá "
            "jen JEDNOU - klíče doplněné automaticky k plochám tak nemůžou "
            "nic zdvojit."
        ),
    )
    unit_price = models.DecimalField(
        "Cena za m²/rok (přebíjí Ceník)", max_digits=12, decimal_places=4, null=True, blank=True,
        help_text=(
            "Jen pro typ 'Dle výměry (m²)'. Dohodnutá cena Kč/m²/rok pro TUTO "
            "kartu - přebíjí cenu z Ceníku položky (např. individuálně sjednaný "
            "paušál). Nech prázdné, aby se použila cena z Ceníku (implicitní "
            "default). Měsíční částka = Hodnota (m²) × tato cena / 12."
        ),
    )
    meter = models.ForeignKey(
        Meter, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="submeter_keys", verbose_name="Podružné měřidlo"
    )
    unit = models.ForeignKey(
        Unit, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="allocation_keys", verbose_name="Plocha",
        help_text=(
            "U klíčů založených automaticky přes CardUnit.create_default_keys() "
            "(přidání Plochy na Kartu) označuje, ze které konkrétní Plochy klíč "
            "vznikl - podle toho se smaže spolu s ní (viz CardUnit.delete()). "
            "U ručně založených nebo importovaných klíčů (napr. součet více "
            "ploch karty, srážkové vody) zůstává prázdné - jejich mazání se "
            "s žádnou Plochou automaticky neváže."
        ),
    )
    deduct_from_pool = models.BooleanField(
        "Odečíst z celkového nákladu",
        default=True,
        help_text=(
            "Jen pro typ 'Pevná částka' a 'Plocha × cena/m²'. Pokud ANO (výchozí): tato "
            "částka se odečte od celkového nákladu položky a zbytek se rozpočítá ostatním "
            "kartám podle jejich klíčů (klient reálně snižuje sdílený náklad, napr. mel jiz "
            "vlastni smlouvu). Pokud NE: klient zaplatí částku samostatně/navíc a celkový "
            "náklad se mezi ostatní karty rozpočítá beze změny (typicky pausál, ktery "
            "nesouvisí se sdílenym meridlem - napr. teplo bez pripojeni na hlavni odber)."
        ),
    )
    valid_from = models.DateField(
        "Platnost od", null=True, blank=True,
        help_text="Volitelné - typicky se platnost řeší na úrovni celé Karty klienta.",
    )
    valid_to = models.DateField("Platnost do", null=True, blank=True)
    is_billed = models.BooleanField(
        "Fakturovat", default=True,
        help_text=(
            "Odpovídá sloupci 'FinTok' v původních Excel tabulkách klíčů. Pokud NE: "
            "částka se i tak započítá do výpočtu (spravedlivě snižuje podíl ostatních "
            "karet na sdíleném nákladu), ale klientovi se samostatně NEFAKTURUJE - "
            "typicky proto, že už ji má zahrnutou v paušální platbě (nájem + energie "
            "dohromady). Promítá se do BillingLine.is_billed a do klientského PDF "
            "vyúčtování (billing/statement_generator.py)."
        ),
    )

    class Meta:
        verbose_name = "Klíč"
        verbose_name_plural = "Klíče"
        ordering = ["service_item", "client_card"]

    def __str__(self):
        return ""

    @property
    def weight_unit_label(self):
        """Popisek 'Co je váhou' pro typ 'Podle váhy' - meridlo (pokud je
        napojene a ma vlastni popisek) ma prednost pred polozkou (viz
        ServicePoolItem.weight_unit_label help_text - jedna polozka muze
        mit vic ruznych vazenych skupin s ruznym vyznamem vahy)."""
        if self.meter_id and self.meter.weight_unit_label:
            return self.meter.weight_unit_label
        return self.service_item.weight_unit_label

    @property
    def vaha(self):
        """Váha klíče pro dělení - buď zadaná Hodnota, nebo dopočtená.

        Se zapnutým „Váha = vytápěná plocha karty“ se sečtou vytápěná m²
        Ploch karty. Počítá se až tady, ne při zakládání klíče: číslo
        opsané do Hodnoty by se rozešlo s realitou při každé změně ploch
        a nikdo by si toho nevšiml (Daniel 2026-09-05: "musíme zajistit,
        že to provede sám model")."""
        volby = AllocationKey.ZdrojVahy
        if self.weight_source in (volby.PLOCHA, volby.VYTAPENA):
            plochy = self.plochy_pod_meridlem()
            if plochy is None:
                karta = self.client_card
                return karta.plocha_celkem if self.weight_source == volby.PLOCHA else karta.vytapena_plocha
            if self.weight_source == volby.PLOCHA:
                return sum((Decimal(str(cu.area_m2 or 0)) for cu in plochy), Decimal("0"))
            return sum((cu.vytapena_plocha for cu in plochy), Decimal("0"))
        if self.weight_source == volby.OSOBY:
            return Decimal(self.client_card.pocet_osob or 0)
        if self.weight_source == volby.OSOBY_TUV:
            return Decimal(self.client_card.pocet_osob_tuv or 0)
        return self.value or Decimal("0")

    def plochy_pod_meridlem(self):
        """Plochy Karty, ktere meri meridlo klice - nebo None, kdyz klic
        meridlo nema nebo meridlo nema vyplnene Obsluhovane prostory
        (pak se bere cela Karta). Viz Meter.plochy."""
        if not self.meter_id:
            return None
        ids = self.meter.id_obsluhovanych_ploch()
        if not ids:
            return None
        return [cu for cu in self.client_card._plochy_karty() if cu.unit_id in ids]

    def is_valid_for_period(self, period):
        period_start, period_end = period.date_range()
        if not self.client_card.plati_v(period_start, period_end):
            return False
        if self.valid_from and self.valid_from > period_end:
            return False
        if self.valid_to and self.valid_to < period_start:
            return False
        return True


class PriceList(models.Model):
    """
    Ceník - cena za jednotku pro danou položku zásobníku v daném období.
    Pokud pro aktuální období ceník neexistuje, použije se poslední platný
    (viz metoda get_price_for_period) - není tedy nutné zadávat každý měsíc.
    """
    service_item = models.ForeignKey(
        ServicePoolItem, on_delete=models.CASCADE,
        related_name="price_list", verbose_name="Položka zásobníku"
    )
    period = models.ForeignKey(
        Period, on_delete=models.CASCADE,
        related_name="price_list", verbose_name="Období"
    )
    price_per_unit = models.DecimalField(
        "Cena za jednotku (Kč)", max_digits=12, decimal_places=4
    )
    is_estimate = models.BooleanField(
        "Předběžná cena", default=False,
        help_text=(
            "Zaškrtni, když cena není sjednaná ani z faktury, ale jen odhad "
            "do doby, než faktura přijde. Částky z ní dopočítané se v "
            "Nákladech za období označí jako odhad. U cen platných celý rok "
            "(vodné/stočné, pelety) nech vypnuté - tam je dopočet z Ceníku "
            "normální způsob zadání, ne odhad."
        ),
    )
    note = models.CharField("Poznámka", max_length=300, blank=True)

    class Meta:
        verbose_name = "Ceník"
        verbose_name_plural = "Ceníky"
        unique_together = ("service_item", "period")
        ordering = ["-period", "service_item"]

    def __str__(self):
        return f"{self.service_item} – {self.period}: {self.price_per_unit} Kč/j"

    _tracked_fields = ("period_id", "price_per_unit", "note")

    def clean(self):
        if self.period_id and self.period.status == Period.Status.CLOSED and self._price_data_changed():
            raise ValidationError("Období je uzavřené, ceník nejde přidat ani upravit.")

    def _price_data_changed(self):
        """Viz CostEntry._cost_data_changed - povoli ulozit nezmeneny radek
        v uzavrenem obdobi, jen skutecnou zmenu zablokuje."""
        if not self.pk:
            return True
        original = PriceList.objects.filter(pk=self.pk).values(*self._tracked_fields).first()
        if original is None:
            return True
        return any(original[field] != getattr(self, field) for field in self._tracked_fields)

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    @classmethod
    def radek_pro_obdobi(cls, service_item, period, price_cache=None):
        """Jako get_price_for_period, ale vrati cely zaznam Ceniku.

        Potreba tam, kde nestaci samo cislo - hlavne u priznaku
        "Predbezna cena": z dopoctene castky pak jde poznat, jestli je
        to skutecna cena, nebo jen odhad do prichodu faktury."""
        if price_cache is not None:
            for pl in price_cache.get(service_item.id, []):
                if (pl.period.year, pl.period.month) <= (period.year, period.month):
                    return pl
            return None
        return cls.objects.filter(
            service_item=service_item,
        ).filter(
            models.Q(period__year__lt=period.year) |
            models.Q(period__year=period.year, period__month__lte=period.month)
        ).order_by("-period__year", "-period__month").first()

    @classmethod
    def get_price_for_period(cls, service_item, period, price_cache=None):
        """
        Vrátí cenu za jednotku pro dané nebo nejbližší předchozí období.

        `price_cache`: volitelny dict {service_item_id: [PriceList
        serazene sestupne dle obdobi]} pro hromadne predem nactene
        ceniky (viz billing/engine.py calculate_period) - misto
        samostatneho DB dotazu na KAZDE volani se "posledni platna
        cena k datu" dohleda v pameti. Bez cache (vychozi) se chova
        uplne stejne jako drive."""
        if price_cache is not None:
            for pl in price_cache.get(service_item.id, []):
                if (pl.period.year, pl.period.month) <= (period.year, period.month):
                    return pl.price_per_unit
            return None
        entry = cls.objects.filter(
            service_item=service_item,
        ).filter(
            models.Q(period__year__lt=period.year) |
            models.Q(period__year=period.year, period__month__lte=period.month)
        ).order_by("-period__year", "-period__month").first()
        return entry.price_per_unit if entry else None


class CostEntry(models.Model):
    """
    Náklady/spotřeba za období.

    Co se u které položky vyplňuje, rozhoduje
    ServicePoolItem.cost_input - druhé pole se vždycky zamkne:

    "Jen částku" - služby fakturované rovnou částkou (ostraha, úklid,
      revize, srážkové vody): vyplní se amount_czk.
    "Jen množství" - odběry se sjednanou cenou platnou celé období
      (vodné/stočné, pelety): vyplní se amount_units a Kč se dopočítají
      cenou z Ceníku. Částka se nezadává, aby nešlo omylem přebít
      sjednanou cenu.
    "Množství i částku" - odběry, kde faktura uvádí obojí a cena se mění
      po měsících (elektřina, teplo): vyplní se obojí; když částka ještě
      není známá, nechá se prázdná a dopočítá se z Ceníku.

    Prázdné pole a nula nejsou totéž: prázdné znamená "ještě nevím"
    (engine položku vynechá a nahlásí to), nula znamená "za tohle období
    to nic nestálo" (rozúčtuje se nula, nic se nehlásí).
    """
    NOTE_K_DOPLNENI = "K DOPLNĚNÍ"
    service_item = models.ForeignKey(
        ServicePoolItem, on_delete=models.CASCADE,
        related_name="cost_entries", verbose_name="Položka zásobníku"
    )
    period = models.ForeignKey(
        Period, on_delete=models.CASCADE,
        related_name="cost_entries", verbose_name="Období"
    )
    amount_units = models.DecimalField(
        "Fakturované množství (jednotky)",
        max_digits=14, decimal_places=3,
        null=True, blank=True,
        help_text=(
            "Množství z faktury dodavatele (kWh, m³, GJ, kg). Jen u položek, "
            "které mají v Zásobníku služeb zapnuté „Náklad se zadává "
            "v jednotkách“ - u ostatních se nevyplňuje."
        ),
    )
    amount_czk = models.DecimalField(
        "Částka (Kč)",
        max_digits=14, decimal_places=2,
        null=True, blank=True,
        help_text=(
            "Fakturovaná částka. U položek zadávaných v jednotkách ji vyplň, "
            "jen když ji faktura uvádí - jinak nech prázdné a Kč se dopočítají "
            "z Ceníku. Nula je platná odpověď (za tohle období nic nestálo), "
            "prázdné pole znamená „ještě nevím“ a položka se nerozúčtuje."
        ),
    )
    supplier = models.CharField(
        "Dodavatel / zdroj", max_length=100, blank=True,
        help_text=(
            "Vyplň jen když má položka za období VÍC faktur od různých "
            "dodavatelů (např. elektřina FM: TEDOM EAN 240 + SZYPKA EAN, "
            "nebo teplo NJ: pelety + záložní elektrokotel). Náklady se "
            "sečtou a rozúčtují jako jeden celek."
        ),
    )
    price_per_unit = models.DecimalField(
        "Cena za jednotku (Kč)", max_digits=12, decimal_places=4,
        null=True, blank=True,
        help_text=(
            "Přebíjí Ceník. Vyplň, když má tenhle dodavatel jinou cenu než "
            "ostatní - jinak nech prázdné a cena se vezme z Ceníku."
        ),
    )
    unit_of_measure = models.CharField(
        "Jednotka", max_length=20, blank=True,
        help_text=(
            "kWh, m³, GJ, kg… Použije se jen k rozlišení, jestli jdou "
            "množství z více faktur sečíst. Když se jednotky liší (pelety "
            "v kg vs elektrokotel v kWh), rozúčtuje se pouze v Kč a "
            "množství se nikde neukazuje."
        ),
    )
    note = models.CharField("Poznámka", max_length=300, blank=True)

    class Meta:
        verbose_name = "Náklad za období"
        verbose_name_plural = "Náklady za období"
        ordering = ["-period", "service_item"]

    def __str__(self):
        popis = f" ({self.supplier})" if self.supplier else ""
        if self.amount_units is not None:
            return f"{self.service_item} – {self.period}{popis}: {self.amount_units} j"
        return f"{self.service_item} – {self.period}{popis}: {self.amount_czk} Kč"

    @classmethod
    def totals_for(cls, service_item, period, price_cache=None, entries=None):
        """Souhrn VSECH nakladu polozky za obdobi - jedno misto pravdy pro
        engine, sestavy i kontroly.

        Polozka muze mit vic faktur od ruznych dodavatelu (elektrina FM =
        TEDOM + SZYPKA, teplo NJ = pelety + zalozni elektrokotel). Rozuctuje
        se jejich SOUCET jako jeden celek - fyzicky jde o jednu dodavku do
        stejne site, jen fakturovanou nadvakrat.

        Vraci dict:
          czk    - soucet castek (None, kdyz zadnou nelze urcit)
          units  - soucet mnozstvi, ale JEN kdyz maji vsechny faktury
                   stejnou jednotku; pri ruznych jednotkach None, protoze
                   kg pelet a kWh elektriny secist nejde (Daniel 2026-08-16:
                   "budeme resit pouze rozuctovani v Kc, nebudeme ukazovat
                   primo jednotky")
          unit   - ta spolecna jednotka, nebo ""
          count  - kolik faktur se seclo

        `entries`: uz nactene naklady (aby se nedotazovalo znovu v cyklu).
        """
        if entries is None:
            entries = list(cls.objects.filter(service_item=service_item, period=period))
        if not entries:
            return {"czk": None, "units": None, "unit": "", "count": 0}

        czk = None
        for ce in entries:
            castka = ce.get_amount_czk(period, price_cache=price_cache)
            if castka is not None:
                czk = (czk or Decimal("0")) + castka

        # Prazdna jednotka = "neuvedeno", ne "jina jednotka": prevezme
        # vychozi jednotku Tridy (elektro kWh, teplo GJ, voda m3) a velikost
        # pismen nehraje roli. Bez toho TEDOM (prazdne) + SZYPKA ("kwh") na
        # FM 08/2026 vypadaly jako dve ruzne jednotky, fakturovane mnozstvi
        # vyslo None a klientske vyuctovani elektriny prislo o rozpad i o
        # "Jak jsme dosli k cene". Pelety v kg proti prazdnemu zaznamu u
        # tepla (vychozi GJ) se dal secist nedaji. Viz Daniel 2026-09-25.
        vychozi = InvoiceClassColor.default_unit_map().get(service_item.invoice_class, "")

        def _jednotka(ce):
            return (ce.unit_of_measure or "").strip() or vychozi

        jednotky = {_jednotka(ce).casefold() for ce in entries}
        units = None
        if len(jednotky) == 1 and all(ce.amount_units is not None for ce in entries):
            units = sum((ce.amount_units for ce in entries), Decimal("0"))
        return {
            "czk": czk, "units": units,
            "unit": _jednotka(entries[0]) if len(jednotky) == 1 else "",
            "count": len(entries),
        }

    #: O kolik se smi cena z Ceniku lisit od ceny ze skutecnych faktur,
    #: nez se to nahlasi. 25 % pokryje bezne kolisani ceny energii mezi
    #: mesici, ale radovy omyl (100 Kc/kWh misto 4,83) neprojde.
    TOLERANCE_CENY = Decimal("0.25")

    @classmethod
    def realizovana_cena(cls, service_item, do_obdobi=None):
        """Skutecna cena za jednotku z poslednich faktur, nebo (None, None).

        Bere nejnovejsi obdobi (nejvyse `do_obdobi`), ve kterem jsou u VSECH
        nakladu polozky vyplnene jednotky i castka - z nich soucet Kc deleny
        souctem jednotek. Prumeruje se pres dodavatele zamerne: elektrina FM
        chodi ze dvou EAN s ruznou cenou (TEDOM ~5,16, SZYPKA ~2,07 Kc/kWh)
        a smysl ma cena za celou dodavku.

        Slouzi ke kontrole Ceniku, ktery se pouzije, kdyz u nakladu chybi
        castka - viz `cenik_mimo`.
        """
        naklady = cls.objects.filter(
            service_item=service_item,
            amount_units__isnull=False, amount_czk__isnull=False,
        ).select_related("period")
        if do_obdobi is not None:
            naklady = naklady.filter(
                models.Q(period__year__lt=do_obdobi.year)
                | models.Q(period__year=do_obdobi.year,
                           period__month__lte=do_obdobi.month)
            )
        podle_obdobi = {}
        for ce in naklady:
            podle_obdobi.setdefault(ce.period, []).append(ce)
        for obdobi in sorted(podle_obdobi, key=lambda o: (o.year, o.month), reverse=True):
            radky = podle_obdobi[obdobi]
            # obdobi se pocita jen cele - kdyz je jedna ze dvou faktur
            # zadana bez mnozstvi, vyslo by z nej nesmyslne vysoke Kc/j
            if cls.objects.filter(service_item=service_item, period=obdobi).count() != len(radky):
                continue
            jednotky = sum((ce.amount_units for ce in radky), Decimal("0"))
            if jednotky > 0:
                castka = sum((ce.amount_czk for ce in radky), Decimal("0"))
                return (castka / jednotky).quantize(Decimal("0.0001")), obdobi
        return None, None

    @classmethod
    def cenik_mimo(cls, service_item, period, entries=None, price_cache=None):
        """Hlida cenu z Ceniku proti cene ze skutecnych faktur.

        Kdyz u nakladu chybi castka v Kc, dopocita se z Ceniku - a nikde se
        pak nepozna, ze cena v Ceniku byla zastarala nebo jen zkusmo zadana.
        Presne to se stalo v 08/2026: u FM zustala v Ceniku elektrina za
        100 Kc/kWh (skutecnych 4,83), Daniel zadal jen kWh a vyuctovani
        vyslo 761 500 Kc misto 36 000 (Daniel 2026-09-01).

        Vraci text varovani, nebo None kdyz je vse v poradku. Kontroluje se
        jen tam, kde je s cim porovnavat: polozka fakturovana vzdycky jen
        v jednotkach (teplo NJ - pelety) zadnou skutecnou cenu nema a
        varovani nedostane.
        """
        if service_item.cenik_prodejni:
            return None
        if entries is None:
            entries = list(cls.objects.filter(service_item=service_item, period=period))
        # cena z Ceniku se uplatni jen u nakladu bez castky a bez vlastni ceny
        if not any(ce.amount_czk is None and ce.amount_units is not None
                   and ce.price_per_unit is None for ce in entries):
            return None
        cena_cenik = PriceList.get_price_for_period(
            service_item, period, price_cache=price_cache)
        if not cena_cenik:
            return None
        cena_skutecna, obdobi = cls.realizovana_cena(service_item, do_obdobi=period)
        if cena_skutecna is None or cena_skutecna <= 0:
            return None
        odchylka = abs(cena_cenik - cena_skutecna) / cena_skutecna
        if odchylka <= cls.TOLERANCE_CENY:
            return None
        # Decimal.normalize() by ze 100.0000 udelalo "1E+2"
        cislo = lambda d: ("%f" % d).rstrip("0").rstrip(".").replace(".", ",")
        return (
            "cena {} Kč/j z Ceníku se {}× liší od ceny ze skutečných faktur "
            "({} Kč/j podle {}). Náklad je zadaný jen v jednotkách, takže se "
            "počítá z Ceníku - zkontroluj, jestli nechybí částka v Kč."
        ).format(cislo(cena_cenik),
                 cislo((cena_cenik / cena_skutecna).quantize(Decimal("0.1"))),
                 cislo(cena_skutecna), obdobi)

    _tracked_fields = ("period_id", "amount_units", "amount_czk", "note")

    def clean(self):
        """0 a prázdné pole NEJSOU totéž a obojí jde zadat:

        * prázdné = "ještě nevím" - engine položku za dané období vynechá
          a nahlásí to jako varování,
        * 0 = "vím, že to za tohle období nic nestálo" - rozúčtuje se
          nula a nic se nehlásí.

        Sezonní služby (odklizení sněhu, revize) mají v části roku
        skutečně nulový náklad a nula je pro ně správná odpověď; dřív
        se zakazovala, takže se musely nechávat prázdné a hlásily se
        každý měsíc jako nezadané. Viz Daniel 2026-09-04."""
        if self.period_id and self.period.status == Period.Status.CLOSED and self._cost_data_changed():
            raise ValidationError("Období je uzavřené, náklad nejde přidat ani upravit.")
        if self.service_item_id and self._cost_data_changed():
            zpusob = self.service_item.cost_input
            volby = ServicePoolItem.ZadaniNakladu
            if self.amount_units is not None and zpusob == volby.CASTKA:
                raise ValidationError({
                    "amount_units": (
                        "U položky „%s“ se množství nezadává - fakturuje se rovnou "
                        "částkou. Vyplň jen Částku (Kč). Kdyby to tak být nemělo, "
                        "přepni u položky v Zásobníku služeb „Jak se zadává náklad“."
                    ) % self.service_item.name
                })
            if self.amount_czk is not None and zpusob == volby.MNOZSTVI:
                raise ValidationError({
                    "amount_czk": (
                        "U položky „%s“ se částka nezadává - dopočítá se z množství "
                        "cenou z Ceníku. Vyplň jen Fakturované množství. Kdyby "
                        "faktura částku uváděla a měla se přebít, přepni u položky "
                        "v Zásobníku služeb „Jak se zadává náklad“ na „Množství "
                        "i částku“."
                    ) % self.service_item.name
                })

    def _cost_data_changed(self):
        """True pro novy naklad nebo pokud se u existujiciho zmenil nektery
        ze sledovanych udaju (obdobi/mnozstvi/castka/poznamka). Diky tomu
        jde v uzavrenem obdobi ulozit nezmeneny zaznam (napr. hromadny save
        v adminu), jen skutecna zmena se zablokuje - stejny princip jako
        MeterReading._reading_data_changed."""
        if not self.pk:
            return True
        original = CostEntry.objects.filter(pk=self.pk).values(*self._tracked_fields).first()
        if original is None:
            return True
        return any(original[field] != getattr(self, field) for field in self._tracked_fields)

    @classmethod
    def posledni_cena_na_nakladu(cls, service_item, pred_obdobim):
        """Cena za jednotku z nejnovejsiho drivejsiho Nakladu polozky: bud
        primo zadana cena, nebo Kc / mnozstvi. Pro polozky s prodejnim
        Cenikem (ServicePoolItem.cenik_prodejni), kde se nakladova cena
        z Ceniku vzit neda. Vraci None, kdyz zadna neni."""
        drivejsi = cls.objects.filter(service_item=service_item).filter(
            models.Q(period__year__lt=pred_obdobim.year)
            | models.Q(period__year=pred_obdobim.year, period__month__lt=pred_obdobim.month)
        ).order_by("-period__year", "-period__month", "-pk")
        for ce in drivejsi:
            if ce.price_per_unit is not None:
                return ce.price_per_unit
            if ce.amount_czk is not None and ce.amount_units:
                return (ce.amount_czk / ce.amount_units).quantize(Decimal("0.0001"))
        return None

    def save(self, *args, **kwargs):
        """Jakmile se doplni amount_units nebo amount_czk, sama zmizi
        znacka NOTE_K_DOPLNENI (davala ji drivejsi akce u Obdobi
        "Vygenerovat chybějící Náklady", zrusena 2026-09-25) - jinak by v Poznamce
        zustavala navzdy, i kdyz uz zaznam neni "k doplneni", a matla by
        pozdejsi hledani/filtr Stav=Nevyplneno."""
        self.clean()
        if self.note == self.NOTE_K_DOPLNENI and (self.amount_units is not None or self.amount_czk is not None):
            self.note = ""
        # Prodejni Cenik (srazkove vody) na Naklad nesmi - kdyz Daniel zada
        # jen mnozstvi, cena za jednotku se vezme z minuleho mesice, jinak
        # by Naklad zustal bez castky. Cena se pak ukaze v seznamu Nakladu
        # (Kc/j, zdroj "cena na nakladu"), takze jde zkontrolovat.
        # Daniel 2026-12-13.
        if (self.amount_units is not None and self.amount_czk is None
                and self.price_per_unit is None and self.service_item_id
                and self.service_item.cenik_prodejni and self.period_id):
            self.price_per_unit = CostEntry.posledni_cena_na_nakladu(self.service_item, self.period)
        # Dodavatele prevezme jen NOVY Naklad, a jen kdyz je jednoznacny
        # (jedno Odberne misto s vyplnenym dodavatelem na tuhle polozku).
        # Pozdeji smazany nebo prepsany dodavatel se znovu nedoplnuje.
        # Daniel 2026-11-10.
        if not self.pk and not self.supplier and self.service_item_id:
            dodavatele = set(
                SupplyPoint.objects.filter(cost_item_id=self.service_item_id)
                .exclude(supplier="").values_list("supplier", flat=True)
            )
            if len(dodavatele) == 1:
                self.supplier = dodavatele.pop()
        super().save(*args, **kwargs)

    def get_amount_czk(self, period=None, price_cache=None):
        """Vrátí částku v Kč - buď přímo, nebo přes ceník.

        `price_cache`: viz PriceList.get_price_for_period - predano dal
        beze zmeny."""
        if self.amount_czk is not None:
            return self.amount_czk
        if self.amount_units is not None:
            # Cena primo na nakladu ma prednost pred Cenikem - dodavatele
            # jedne polozky mivaji ruzne ceny (elektrina FM: TEDOM vs
            # SZYPKA), takze jedna cena v Ceniku by nestacila.
            # Zaokrouhleni na halere je tu schvalne: bez nej vysel soucin
            # v plne presnosti Decimalu a nulove mnozstvi se pak tisklo
            # jako "0E-7 Kc" (0 kg pelet krat cena z Ceniku). Kc jsou
            # penize, halere staci. Viz Daniel 2026-09-05.
            if self.price_per_unit is not None:
                return (self.amount_units * self.price_per_unit).quantize(Decimal("0.01"))
            # Ceník prodejní ceny za m² (srážkové vody) s nákladem nemá nic
            # společného - 8. 12. 2026 se tam kvůli chybějící ceně na Nákladu
            # zadala nákladová cena a klientům se zvedla cena za m².
            if self.service_item.cenik_prodejni:
                return None
            p = period or self.period
            price = PriceList.get_price_for_period(self.service_item, p, price_cache=price_cache)
            if price:
                return (self.amount_units * price).quantize(Decimal("0.01"))
        return None


def _cesta_podkladove_faktury(instance, filename):
    """podkladove_faktury/RRRR/MM/<soubor> - na R2 serazene po obdobich."""
    p = instance.period
    return f"podkladove_faktury/{p.year}/{p.month:02d}/{filename}"


class NapojeniUcetnictvi(models.Model):
    """Napojeni na ucetni system - jeden zaznam za pronajimatele (kazdy
    muze uctovat jinde: CALAMARI SE v ABRA Flexi, pozdeji treba MyUcto).

    Odtud se bere, s cim se porovnavaji vydane faktury (porovnat_energie_flexi,
    porovnat_najem_flexi - core/ucetnictvi.py) a odkud se dotahuji podkladove
    faktury dodavatelu pro klientsky portal (zatim jen z ABRA; jinak se
    nahravaji rucne). Portal cte PDF z R2, takze na ucetnim systemu
    nezavisi.

    Pristupove udaje do databaze nepatri (Daniel 2026-09-25): ABRA ma
    FLEXI_URL, FLEXI_COMPANY, FLEXI_USER, FLEXI_PASS v promennych na
    Railway, MyUcto token v promenne, jejiz NAZEV je v poli token_promenna.

    Do 2026-12 to byl jediny zaznam pro celou aplikaci (pk=1); migrace 0126
    ho priradila pronajimateli arealu FM/NJ. Pronajimatel bez zaznamu =
    zadny ucetni system (faktury rucne). Daniel 2026-12-20."""

    class System(models.TextChoices):
        ABRA_FLEXI = "abra_flexi", "ABRA Flexi"
        MYUCTO = "myucto", "MyÚčto (zatím jen čtení faktur)"
        RUCNE = "rucne", "Žádný – faktury se nahrávají ručně"

    pronajimatel = models.OneToOneField(
        "Client", null=True, on_delete=models.PROTECT, related_name="napojeni_ucetnictvi",
        verbose_name="Pronajímatel", limit_choices_to={"is_landlord": True},
    )
    system = models.CharField(
        "Účetní systém", max_length=20, choices=System.choices, default=System.ABRA_FLEXI,
        help_text=(
            "ABRA Flexi: porovnání faktur s vyúčtováním a u Období akce „Dotáhnout "
            "podkladové faktury z ABRA“.\n"
            "MyÚčto: zatím jen porovnání vydaných faktur; podkladové faktury se "
            "nahrávají ručně v Nastavení → Podkladové faktury.\n"
            "Ručně jde podkladovou fakturu přidat vždy, třeba pelety."
        ),
    )
    myucto_url = models.URLField(
        "Adresa MyÚčta", default="https://myucto.cz", blank=True,
        help_text="Jen u vlastní instalace MyÚčta je potřeba změnit.",
    )
    token_promenna = models.CharField(
        "Proměnná s API tokenem", max_length=60, default="MYUCTO_TOKEN", blank=True,
        help_text=(
            "Název proměnné na Railway, ve které je API token MyÚčta (Firma → API "
            "tokeny, stačí oprávnění „čtení“). Token sám se sem nepíše."
        ),
    )

    class Meta:
        verbose_name = "Napojení na účetnictví"
        verbose_name_plural = "Napojení na účetnictví"

    def __str__(self):
        return f"{self.pronajimatel or 'Bez pronajímatele'} – {self.get_system_display()}"

    def delete(self, *args, **kwargs):
        """Nastaveni se nemaze (prepne se na Zadny)."""

    @classmethod
    def nacti(cls, pronajimatel=None):
        """Napojeni daneho pronajimatele. Bez zaznamu = Zadny system.
        Bez pronajimatele (prikaz, nezvoleny v adminu) prvni zaznam -
        chovani z doby, kdy bylo napojeni jedno pro celou aplikaci."""
        if pronajimatel is None:
            return cls.objects.order_by("pk").first() or cls(system=cls.System.RUCNE)
        return (cls.objects.filter(pronajimatel=pronajimatel).first()
                or cls(pronajimatel=pronajimatel, system=cls.System.RUCNE))


class PodkladovaFaktura(models.Model):
    """Faktura dodavatele (prijata faktura v ABRA Flexi), ze ktere vznikl
    naklad polozky za obdobi. Klientsky portal ji nabizi ke stazeni -
    klient si tak muze overit cenu a mnozstvi, ze kterych se jeho
    vyuctovani pocita. Viz Daniel 2026-09-25: "nekdy chteji videt
    podkladove faktury"; ukazuje se kazdemu klientovi, vcetne toho, ze na
    fakture je cely areal (celkova spotreba a nakupni cena).

    Vaze se na POLOZKU A OBDOBI, ne na konkretni Naklad za obdobi:
    naklady se casto zadavaji rucne, jedna polozka muze mit vic faktur
    (FM elektrina = TEDOM + SZYPKA), jedna faktura muze kryt vic polozek
    (SMVAK NJ = voda i srazkove) i vic mesicu (ctvrtletni srazkove).

    PDF se kopiruje na R2 (pole soubor) a portal ho cte odtud - viz
    NapojeniUcetnictvi. Z ABRA se plni akci u Obdobi nebo prikazem
    propojit_podkladove_faktury (core/podkladove_faktury.py), jinak se
    faktura prida rucne v adminu."""

    service_item = models.ForeignKey(
        "ServicePoolItem", on_delete=models.CASCADE, related_name="podkladove_faktury",
        verbose_name="Položka zásobníku",
    )
    period = models.ForeignKey(
        "Period", on_delete=models.CASCADE, related_name="podkladove_faktury",
        verbose_name="Období",
    )
    flexi_id = models.PositiveIntegerField(
        "ID faktury v ABRA", null=True, blank=True,
        help_text="Vyplněno u faktur dotažených z ABRA, u ručně nahraných prázdné.",
    )
    kod = models.CharField("Číslo dokladu", max_length=40)
    dodavatel = models.CharField("Dodavatel", max_length=200, blank=True)
    popis = models.CharField("Popis", max_length=200, blank=True)
    priloha_id = models.PositiveIntegerField("ID přílohy v ABRA", null=True, blank=True)
    nazev_souboru = models.CharField("Název souboru", max_length=255, blank=True)
    # Kopie PDF na R2 - portal cte odtud, ne z ucetnictvi (viz
    # NapojeniUcetnictvi). Jeden soubor muze sdilet vic radku, kdyz jedna
    # faktura kryje vic polozek nebo mesicu.
    soubor = models.FileField(
        "PDF faktury", upload_to=_cesta_podkladove_faktury, storage=R2MediaStorage(), blank=True,
    )
    nacteno = models.DateTimeField("Naposledy změněno", auto_now=True)

    class Meta:
        verbose_name = "Podkladová faktura"
        verbose_name_plural = "Podkladové faktury"
        ordering = ["period__year", "period__month", "service_item__name", "kod"]
        constraints = [
            models.UniqueConstraint(
                fields=["service_item", "period", "flexi_id"], name="podkladova_faktura_jednou",
            ),
        ]

    def __str__(self):
        return f"{self.kod} – {self.dodavatel}"


class BillingLine(models.Model):
    client_card = models.ForeignKey(
        ClientCard, on_delete=models.CASCADE, related_name="billing_lines", verbose_name="Karta klienta"
    )
    period = models.ForeignKey(
        Period, on_delete=models.CASCADE, related_name="billing_lines", verbose_name="Období"
    )
    service_item = models.ForeignKey(
        ServicePoolItem, on_delete=models.CASCADE, related_name="billing_lines", verbose_name="Položka zásobníku"
    )
    amount = models.DecimalField("Částka (Kč)", max_digits=14, decimal_places=2)
    units = models.DecimalField(
        "Množství (jednotky)", max_digits=14, decimal_places=3,
        null=True, blank=True,
        help_text="Přidělené jednotky (kWh, m³...) včetně poměrných ztrát.",
    )
    share = models.DecimalField("Podíl", max_digits=8, decimal_places=6, null=True, blank=True)
    calc_detail = models.JSONField("Detail výpočtu", default=dict, blank=True)
    is_billed = models.BooleanField(
        "Fakturováno klientovi", default=True,
        help_text=(
            "Snímek AllocationKey.is_billed v okamžiku výpočtu (viz billing/engine.py) - "
            "částka se počítala do rozpočtu vždy, ale pokud NE, klientovi se v PDF "
            "vyúčtování nepřipočítá do částky k úhradě (už ji má v paušálu)."
        ),
    )

    class Meta:
        verbose_name = "Vyúčtovaná položka"
        verbose_name_plural = "Vyúčtované položky"
        # Karta muze mit na polozce dva radky - fakturovany a nefakturovany
        # (pausal + skutecny podil, viz billing/engine.py, 3) sestaveni).
        unique_together = ("client_card", "period", "service_item", "is_billed")
        ordering = ["-period", "client_card", "service_item", "-is_billed"]

    def __str__(self):
        return f"{self.client_card} – {self.service_item} – {self.period}: {self.amount} Kč"

    @property
    def invoice_class(self):
        return self.service_item.invoice_class


class CardUnit(models.Model):
    """Vazba karty klienta na plochu - karta může mít více ploch."""

    card = models.ForeignKey(
        ClientCard, on_delete=models.CASCADE, related_name="card_units", verbose_name="Karta"
    )
    unit = models.ForeignKey(
        Unit, on_delete=models.CASCADE, related_name="card_units", verbose_name="Plocha"
    )
    rate_per_m2 = models.DecimalField(
        "Cena Kč/m²/rok", max_digits=10, decimal_places=2, null=True, blank=True
    )
    area_m2_override = models.DecimalField(
        "Výměra (m²) - úprava",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Vyplnit jen pokud se liší od výměry v zásobníku (např. pronajatá část plochy).",
    )
    monthly_rent_override = models.DecimalField(
        "Sjednané nájemné (Kč/měsíc)",
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text=(
            "Vyplň, když je s klientem sjednaná PEVNÁ měsíční částka a ne "
            "sazba za m² - typicky u nájmu za několik kanceláří dohromady. "
            "Přebíjí výpočet z Ceny Kč/m²/rok, takže ji nemusíš zpětně "
            "dopočítávat. Nech prázdné, když se nájem počítá z výměry."
        ),
    )
    rent_not_invoiced = models.DecimalField(
        "Nefakturovaná část (Kč/měsíc)",
        max_digits=10, decimal_places=2, default=Decimal("0"),
        help_text=(
            "Část měsíčního nájmu za tuto plochu, kterou klient platí bez "
            "dokladu - do nájmu a sestav se počítá dál, ale NEfakturuje se "
            "a nevstupuje do koeficientu DPH (není zdanitelné plnění). "
            "Nech 0, pokud se fakturuje celý nájem."
        ),
    )

    class Meta:
        verbose_name = "Plocha karty"
        verbose_name_plural = "Plochy karty"
        unique_together = ("card", "unit")

    def __str__(self):
        return ""

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        # Nova Plocha karty bez sazby si vezme Cenu Kc/m2/rok z Predmetu
        # najmu - prevod z planku ji jinak nechaval prazdnou. Daniel 2026-10-28.
        if is_new and self.rate_per_m2 is None and self.unit_id:
            self.rate_per_m2 = self.unit.rate_per_m2_year
        super().save(*args, **kwargs)
        if is_new:
            # vybrane_sluzby: id Vychozich sluzeb, ze kterych se maji Klice
            # zalozit (prevod z planku nechava vybrat) - None = vsechny.
            self.create_default_keys(getattr(self, "vybrane_sluzby", None))
            self.card.doplnit_areal_do_popisu()

    def delete(self, *args, **kwargs):
        """Smaze i Klice vznikle z teto Plochy (viz create_default_keys -
        pozna se podle AllocationKey.unit=tato Plocha). Pokud stejnou
        polozku ma i jina Plocha karty, jeji vlastni klic zustava
        needotceny (kazda Plocha ma od 2026-08 svuj VLASTNI klic, ne
        sdileny/scitany - viz konverzace s Danielem, scitani resi az
        samostatna funkce Konsolidace)."""
        AllocationKey.objects.filter(client_card=self.card, unit=self.unit).delete()
        super().delete(*args, **kwargs)

    def create_default_keys(self, sluzby=None):
        """Kazda Plocha si vytvori VLASTNI Klice (uz ne get_or_create
        sdileny s jinou Plochou stejne karty pro stejnou polozku - to
        drive znamenalo, ze druha Plocha se stejnou polozkou svou
        hodnotu proste ztratila, nic se nesecetlo). Karta tak muze mit
        vic klicu se stejnou polozkou/typem najednou - billing/engine.py
        je pro vazene i pevne typy stejne SECTE pri vypoctu (kazdy klic
        pricte svou hodnotu do stejneho client_card_id), takze na vysledek
        to nema vliv, jen na prehlednost v adminu - tu resi Konsolidace.
        `unit=self.unit` oznacuje, ze klic vznikl z TETO Plochy, aby ho
        slo smazat spolu s ni (viz delete() vyse).

        `sluzby` = id Vychozich sluzeb, ktere se maji pouzit (None = vsechny)
        - prazdna kancelar na Karte pronajimatele nema spotrebu na meridle
        patra, takze se ji takovy klic zakladat nema. Daniel 2026-10-29."""
        for unit_service in self.unit.unit_services.all():
            if sluzby is not None and unit_service.pk not in sluzby:
                continue
            if unit_service.allocation_type == AllocationKey.AllocationType.AREA_PRICE:
                # Hodnota klice = skutecna vymera teto plochy na karte (vc.
                # pripadneho area_m2_override), ne rucne zadana hodnota v
                # UnitService - cena/m2 se pak bere z Ceniku polozky.
                value = self.area_m2
            else:
                value = unit_service.value
            # Kdyz uz karta u te polozky klic s dopoctenou vahou ma, prevezme
            # ho i novy klic. Jinak by k dopoctene plose pribyla jeste rucni
            # hodnota z Vychozi sluzby a secetly by se - kdezto dopoctene
            # vahy engine za kartu zapocita jen jednou. Viz Daniel 2026-09-07
            # a billing/engine._weighted_shares.
            zdroj = (
                AllocationKey.objects
                .filter(client_card=self.card, service_item=unit_service.service_item)
                .exclude(weight_source="")
                .values_list("weight_source", flat=True)
                .first()
            ) or unit_service.weight_source
            # Starsi Vychozi sluzba bez zdroje i hodnoty by dala vahu 0 -
            # radsi zdroj podle ostatnich Karet areálu (navrh_zdroje_vahy).
            if (not zdroj and value is None
                    and unit_service.allocation_type == AllocationKey.AllocationType.WEIGHTED_COUNT):
                zdroj = navrh_zdroje_vahy(unit_service.service_item, unit_service.meter)
            AllocationKey.objects.create(
                client_card=self.card,
                service_item=unit_service.service_item,
                meter=unit_service.meter,
                unit=self.unit,
                allocation_type=unit_service.allocation_type,
                value=None if zdroj else value,
                weight_source=zdroj,
            )

    @property
    def area_m2(self):
        if self.area_m2_override is not None:
            return self.area_m2_override
        return self.unit.area_m2

    def najem_lze_zdanit(self, klient=None):
        """Da se najem za tuhle Plochu zdanit?

        Najem je podle §56a od DPH osvobozeny a zdanit ho lze jen tehdy,
        kdyz jsou platci OBE strany - pronajimatel, ktery sam platcem
        neni, DPH naucovat nemuze a nema z ceho (areal DV je vedeny na
        fyzickou osobu neplatce). U stavby pro bydleni to neplati vubec:
        byt se podle §56a odst. 3 zdanit neda ani platci.

        Rozhoduje se za plochu, ne za kartu - karta muze mit plochy ve
        dvou arealech s ruznymi pronajimateli, nebo byt i nebytovy prostor
        zaroven. Viz Daniel 2026-08-24 (klient POKUS).

        Presunuto sem z core.admin (ClientCardAdmin._plocha_se_dani), aby
        stejne pravidlo pouzivala i Karta v PDF - poznamka "najemne je bez
        DPH" se tiskne podle nej. `klient` jde predat, kdyz ho volajici uz
        ma nacteneho."""
        klient = klient or self.card.client
        unit = self.unit
        pronajimatel = unit.site.landlord if unit.site.landlord_id else None
        return bool(
            klient.vat_payer
            and pronajimatel and pronajimatel.vat_payer
            and not unit.is_residential
            # Obe strany platci se mohou dohodnout, ze najem zustane
            # osvobozeny (ClientCard.najem_bez_dph). Daniel 2026-10-15.
            and not self.card.najem_bez_dph
        )

    @property
    def vytapena_plocha(self):
        """Kolik m² se topí z TÉHLE plochy na kartě - 0 u nevytápěné.

        Bere výměru z Karty (Plocha na kartě může mít vlastní výměru -
        AB 1.14 má 8 m² u Aktiv Novostav a 4 m² u Andělů), ale Vytápěná
        plocha zadaná na Prostoru má přednost: tam se vysloveně říká,
        kolik z prostoru se topí."""
        if not self.unit.is_heated:
            return Decimal("0")
        if self.unit.heated_area_m2 is not None:
            return self.unit.heated_area_m2
        return self.area_m2 or Decimal("0")

    @property
    def monthly_rent(self):
        """Mesicni najem za tuhle plochu.

        Sjednana pevna castka (monthly_rent_override) ma prednost pred
        vypoctem z Ceny Kc/m2/rok - u najmu dohodnuteho jednou sumou za
        vic kancelari by se jinak musela sazba za m2 zpetne dopocitavat,
        aby vysla ta spravna castka. Stejny princip jako
        AllocationKey.unit_price vuci Ceniku. Viz Daniel 2026-08-17."""
        if self.monthly_rent_override is not None:
            return self.monthly_rent_override
        if self.rate_per_m2 and self.area_m2:
            return round(self.area_m2 * self.rate_per_m2 / 12, 2)
        return None


class UnitService(models.Model):
    """
    Výchozí služby přiřazené k ploše - při přidání plochy na kartu
    se automaticky vytvoří klíče pro tyto služby.
    """

    unit = models.ForeignKey(
        Unit, on_delete=models.CASCADE, related_name="unit_services", verbose_name="Plocha"
    )
    service_item = models.ForeignKey(
        ServicePoolItem, on_delete=models.CASCADE, related_name="unit_services", verbose_name="Služba"
    )
    allocation_type = models.CharField(
        "Typ rozpočtu", max_length=20,
        choices=AllocationKey.AllocationType.choices,
        default=AllocationKey.AllocationType.WEIGHTED_COUNT
    )
    value = models.DecimalField(
        "Hodnota", max_digits=12, decimal_places=4, null=True, blank=True
    )
    meter = models.ForeignKey(
        Meter, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="unit_services", verbose_name="Měřidlo"
    )
    # Stejne volby jako na Klici - prenasi se do Klicu, ktere z Vychozi
    # sluzby vzniknou. Bez nej musel Daniel u "Podle vahy" znat napr.
    # vytapenou plochu a klice z planku vznikaly s vahou 0 (GIGAFACT,
    # MYWAYTRADE). Daniel 2026-10-28.
    weight_source = models.CharField(
        "Odkud brát váhu", max_length=20, blank=True,
        choices=AllocationKey.ZdrojVahy.choices, default=AllocationKey.ZdrojVahy.HODNOTA,
        help_text=(
            "Váha se spočítá z Karty, na kterou plocha přijde – nemusíš znát "
            "výměru ani počet osob. Když necháš „Hodnota zadaná ručně“ "
            "a Hodnotu prázdnou, doplní se to, co u téhle položky a měřidla "
            "používají ostatní Karty areálu."
        ),
    )

    class Meta:
        verbose_name = "Výchozí služba plochy"
        verbose_name_plural = "Výchozí služby plochy"
        unique_together = ("unit", "service_item", "meter")

    def __str__(self):
        return ""

    def save(self, *args, **kwargs):
        if (self.allocation_type == AllocationKey.AllocationType.WEIGHTED_COUNT
                and not self.weight_source and self.value is None and self.service_item_id):
            self.weight_source = navrh_zdroje_vahy(self.service_item, self.meter)
        super().save(*args, **kwargs)
