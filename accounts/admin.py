from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User as AuthUser
from django.db.models import Q
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget

from core.admin_mixins import ModelAdmin
from .models import User

try:
    admin.site.unregister(AuthUser)
except admin.sites.NotRegistered:
    pass


@admin.register(User)
class CustomUserAdmin(ModelAdmin, UserAdmin):
    add_fieldsets = (
        (None, {
            "classes": ("wide",),
            "fields": ("username", "password1", "password2", "role", "sites", "client"),
        }),
    )
    fieldsets = (
        UserAdmin.fieldsets[0],
        # Fotka patri k osobnim udajum (jmeno, e-mail), proto se pridava
        # do te sekce misto vlastni - viz panel uzivatele dole v menu
        # (templates/unfold/helpers/user_panel.html).
        (
            UserAdmin.fieldsets[1][0],
            {**UserAdmin.fieldsets[1][1],
             "fields": (*UserAdmin.fieldsets[1][1]["fields"], "photo")},
        ),
        ("Role a přístup", {"fields": ("role", "client", "sites")}),
        *UserAdmin.fieldsets[2:],
    )
    list_display = ("nahled_fotky", "username", "email", "role", "client", "is_active")
    list_display_links = ("nahled_fotky", "username")
    list_filter = ("role", "is_active")

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Formularovy prvek pro Fotku si u ulozeneho souboru vykresluje
        odkaz "Aktualne: ...", pri kterem sahne na .url. Kdyz je uloziste
        nedostupne (chybna/chybejici konfigurace R2, vypadek), shodilo by
        to celou stranku uzivatele - proto se v takovem pripade tvarime,
        ze soubor nahrany neni, a nabidne se jen pole pro nahrani."""
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "photo" and formfield is not None:
            def is_initial(value):
                # Pozor: puvodni Djangovo is_initial dela
                # getattr(value, "url", False), coz pohlti jen chybejici
                # atribut - ne chybu uloziste. Proto se nevola vubec.
                try:
                    return bool(value and value.url)
                except Exception:
                    return False

            formfield.widget.is_initial = is_initial
        return formfield

    @admin.display(description="Fotka")
    def nahled_fotky(self, obj):
        """Male kolecko s fotkou primo v seznamu, aby bylo hned videt,
        kdo ji ma. Podepsana URL z R2 plati hodinu, proto se generuje az
        pri zobrazeni (viz User.photo_url a core/storage.py)."""
        from django.utils.html import format_html

        url = obj.photo_url
        if not url:
            return "—"
        return format_html(
            '<img src="{}" alt="" style="width:28px; height:28px; '
            'border-radius:50%; object-fit:cover; display:block;">', url
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Klient se nabizi jen z kontextu zvoleneho pronajimatele.

        Uzivatelu se zaklada malo, ale formular jinak vypsal uplne vsechny
        klienty obou pronajimatelu - viz core/pronajimatele.py. Uz
        prirazeny klient zustava v nabidce vzdycky, jinak by ho ulozeni
        pod druhym pronajimatelem potichu vymazalo. Daniel 2026-12-30."""
        if db_field.name == "client":
            from core import pronajimatele
            from core.models import Client

            podminka = Q(pk__in=pronajimatele.klienti(request).values("pk"))
            uzivatel_id = (request.resolver_match.kwargs.get("object_id")
                           if request.resolver_match else None)
            if uzivatel_id:
                podminka |= Q(users__pk=uzivatel_id)
            kwargs["queryset"] = Client.objects.filter(podminka).distinct().order_by("name")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """Arealy VSECH pronajimatelu, ne jen toho zvoleneho.

        Pristup patri uzivateli a spravce muze mit arealy obou. Driv se
        nabizely jen arealy zvoleneho pronajimatele a ulozeni ty druhe
        smazalo - David prisel o FM, kdyz dostal DV. Prazdny seznam navic
        znamena pristup ke vsem (User.get_accessible_sites).
        Zaskrtavatka misto seznamu, kde se vyber snadno zrusi klikem.
        Daniel 2026-12-30."""
        if db_field.name == "sites":
            from core.models import Site

            kwargs["queryset"] = Site.objects.select_related("landlord").order_by("name")
            kwargs["widget"] = UnfoldAdminCheckboxSelectMultipleWidget()
            pole = super().formfield_for_manytomany(db_field, request, **kwargs)
            pole.label_from_instance = lambda a: (
                f"{a.name} – {a.landlord.name}" if a.landlord_id else a.name
            )
            return pole
        return super().formfield_for_manytomany(db_field, request, **kwargs)
