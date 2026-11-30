"""Municipalidad and Ubigeo admin classes."""

from django import forms
from django.contrib import admin
from django.contrib.admin import RelatedOnlyFieldListFilter
from django.utils.text import capfirst

from modules.entidades.domain.models import (
    Municipalidad,
    UbigeoDepartamento,
    UbigeoProvincia,
    UbigeoDistrito,
)

#: FKs of ``Municipalidad`` that declare a callable ``choices`` sequence.
CAMPOS_UBIGEO = ("provincia", "distrito")


@admin.register(Municipalidad)
class MunicipalidadAdmin(admin.ModelAdmin):
    """Lightweight Municipalidad admin without related-record inlines."""

    list_display = ["codigo", "nombre", "provincia", "distrito"]
    search_fields = ["codigo", "nombre"]
    readonly_fields = ["created_at", "updated_at"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("provincia", "distrito")

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Render ``provincia`` / ``distrito`` as a plain relation selector.

        Both FKs declare a callable ``choices``, so Django builds a
        ``TypedChoiceField`` whose accepted values are the *keys* of the
        declared choices. Those keys are ubigeo **names** while the relation
        stores the **pk**, so the stock widget could never store a valid
        value.

        ``ModelAdmin.formfield_for_dbfield`` short-circuits on
        ``db_field.choices`` and never reaches ``formfield_for_foreignkey``,
        hence the override lives here. Dropping the declared choices restores
        a regular ``ModelChoiceField`` (pk value, human readable label)
        without touching the model, its migrations or its data.
        """
        if db_field.name in CAMPOS_UBIGEO:
            return forms.ModelChoiceField(
                queryset=db_field.remote_field.model.objects.all(),
                required=not db_field.blank,
                label=capfirst(db_field.verbose_name),
                help_text=db_field.help_text,
            )
        return super().formfield_for_dbfield(db_field, request, **kwargs)


@admin.register(UbigeoDepartamento)
class UbigeoDepartamentoAdmin(admin.ModelAdmin):
    """Admin for UbigeoDepartamento (top level of ubigeo hierarchy)."""

    list_display = ["nombre"]
    search_fields = ["nombre"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(UbigeoProvincia)
class UbigeoProvinciaAdmin(admin.ModelAdmin):
    """Admin for UbigeoProvincia (second level of ubigeo hierarchy)."""

    list_display = ["nombre", "departamento"]
    search_fields = ["nombre", "departamento__nombre"]
    list_filter = ["departamento"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(UbigeoDistrito)
class UbigeoDistritoAdmin(admin.ModelAdmin):
    """Admin for UbigeoDistrito (third level of ubigeo hierarchy)."""

    list_display = ["nombre", "ubigeo", "provincia"]
    search_fields = ["nombre", "ubigeo", "provincia__nombre"]
    list_filter =         [("provincia__departamento", RelatedOnlyFieldListFilter)]
    readonly_fields = ["created_at", "updated_at"]
