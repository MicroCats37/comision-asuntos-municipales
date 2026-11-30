"""Forms, per-operation configuration and row mapping for the bulk admin entry.

The bulk grid does **not** reimplement the import rules. Its columns are
exactly the logical columns of the existing ``django-import-export``
Resources (``DelegadoOperacionResource`` / ``InspectorOperacionResource``) and
the rows are handed over to those Resources through a ``tablib.Dataset``, so
the manual entry and the Excel import share a single source of truth:

* CIP lookup / profile creation  → ``before_import_row``
* FK resolution (municipalidad, tipo de liquidación, especialidad)
                               → ``before_import_row``
* upsert key and upsert        → ``get_instance``
* validity period creation      → ``after_save_instance``
* period overlap validation     → model constraints (inherited)
"""

from dataclasses import dataclass

from django import forms
from django.core.exceptions import MultipleObjectsReturned
from django.forms import formset_factory

from modules.entidades.domain.models.municipalidad import Municipalidad
from modules.liquidaciones.domain.constants import (
    CategoriaIO,
    DELEGADO_OPERACION_IMPORT_COLUMNS,
    INSPECTOR_OPERACION_IMPORT_COLUMNS,
    TipoDelegado,
    VIGENCIA_DELEGADOS_GUIDANCE,
    VIGENCIA_INSPECTORES_GUIDANCE,
)
from modules.liquidaciones.domain.models import TipoLiquidacion
from modules.liquidaciones.domain.resources import (
    DelegadoOperacionResource,
    InspectorOperacionResource,
)
from modules.usuarios.domain.models.perfil_ingeniero import EspecialidadRevision


class NombreModelChoiceField(forms.ModelChoiceField):
    """``ModelChoiceField`` bound to a non-unique column (``nombre``).

    ``ModelChoiceField.to_python`` resolves the value with ``queryset.get()``,
    which raises ``MultipleObjectsReturned`` when two rows share the same
    value. The especialidad catalog is tiny and its names are unique in
    practice, but a duplicated name must never turn the admin page into a
    500 — the value is rejected as invalid instead.
    """

    def to_python(self, value):
        try:
            return super().to_python(value)
        except MultipleObjectsReturned:
            return None


# ── Field factories ─────────────────────────────────────────────────────────────
# Fields are built through factories so each form class owns its own instances
# (Django deep-copies declared fields per form instance anyway).


def _cip_field() -> forms.CharField:
    """CIP stays textual — its normalization belongs to the importer."""
    return forms.CharField(
        max_length=20,
        required=True,
        label="CIP",
        help_text="CIP del ingeniero (6 dígitos). Debe existir en el registro CIP.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "size": 12}),
    )


def _vigencia_inicio_field(guidance: str) -> forms.DateField:
    return forms.DateField(
        required=True,
        label="Vigencia inicio",
        help_text=guidance,
        widget=forms.DateInput(attrs={"type": "date"}),
    )


def _vigencia_fin_field() -> forms.DateField:
    return forms.DateField(
        required=False,
        label="Vigencia fin",
        help_text="Vacío = vigencia abierta.",
        widget=forms.DateInput(attrs={"type": "date"}),
    )


def _especialidad_field() -> forms.ModelChoiceField:
    return NombreModelChoiceField(
        queryset=EspecialidadRevision.objects.all().order_by("nombre"),
        to_field_name="nombre",
        required=True,
        label="Especialidad",
    )


# ── Forms ───────────────────────────────────────────────────────────────────────


class DelegadoOperacionBulkForm(forms.Form):
    """One row of the DelegadoOperacion bulk grid.

    The field names and their order mirror ``DelegadoOperacionResource``'s
    logical import columns (``IMPORT_COLUMNS``).
    """

    cip = _cip_field()
    municipalidad_codigo = forms.ModelChoiceField(
        queryset=Municipalidad.objects.all().order_by("nombre"),
        to_field_name="codigo",
        required=True,
        label="Municipalidad",
        help_text="Código de la municipalidad (p. ej. L1).",
    )
    tipo = forms.ChoiceField(
        choices=TipoDelegado.choices,
        required=True,
        label="Tipo",
    )
    tipo_liquidacion_codigo = forms.ModelChoiceField(
        queryset=TipoLiquidacion.objects.all().order_by("codigo"),
        to_field_name="codigo",
        required=False,
        label="Tipo de liquidación",
        help_text="Opcional para los delegados.",
    )
    especialidad_nombre = _especialidad_field()
    vigencia_inicio = _vigencia_inicio_field(VIGENCIA_DELEGADOS_GUIDANCE)
    vigencia_fin = _vigencia_fin_field()

    def to_row(self) -> dict[str, str]:
        """Return the import row (logical column → raw value) of this row."""
        data = self.cleaned_data
        tipo_liquidacion = data["tipo_liquidacion_codigo"]
        return {
            "cip": data["cip"].strip(),
            "municipalidad_codigo": data["municipalidad_codigo"].codigo,
            "tipo": data["tipo"],
            "tipo_liquidacion_codigo": (
                tipo_liquidacion.codigo if tipo_liquidacion else ""
            ),
            "especialidad_nombre": data["especialidad_nombre"].nombre,
            "vigencia_inicio": data["vigencia_inicio"].isoformat(),
            "vigencia_fin": (
                data["vigencia_fin"].isoformat() if data["vigencia_fin"] else ""
            ),
        }


class InspectorOperacionBulkForm(forms.Form):
    """One row of the InspectorOperacion bulk grid.

    The field names and their order mirror ``InspectorOperacionResource``'s
    logical import columns (``IMPORT_COLUMNS``).
    """

    cip = _cip_field()
    categoria = forms.ChoiceField(
        choices=CategoriaIO.choices,
        required=True,
        label="Categoría",
        help_text="Categoría del inspector de operaciones (1 a 4).",
    )
    tipo_liquidacion_codigo = forms.ModelChoiceField(
        queryset=TipoLiquidacion.objects.all().order_by("codigo"),
        to_field_name="codigo",
        required=True,
        label="Tipo de liquidación",
    )
    especialidad_nombre = _especialidad_field()
    vigencia_inicio = _vigencia_inicio_field(VIGENCIA_INSPECTORES_GUIDANCE)
    vigencia_fin = _vigencia_fin_field()

    def to_row(self) -> dict[str, str]:
        """Return the import row (logical column → raw value) of this row."""
        data = self.cleaned_data
        return {
            "cip": data["cip"].strip(),
            "categoria": data["categoria"],
            "tipo_liquidacion_codigo": data["tipo_liquidacion_codigo"].codigo,
            "especialidad_nombre": data["especialidad_nombre"].nombre,
            "vigencia_inicio": data["vigencia_inicio"].isoformat(),
            "vigencia_fin": (
                data["vigencia_fin"].isoformat() if data["vigencia_fin"] else ""
            ),
        }


# ── Formsets ────────────────────────────────────────────────────────────────────
# Every row is an *extra* form, therefore an untouched row is empty-permitted:
# blank rows are silently ignored instead of failing the submission.

DelegadoOperacionBulkFormSet = formset_factory(
    DelegadoOperacionBulkForm,
    extra=10,
    can_delete=False,
)

InspectorOperacionBulkFormSet = formset_factory(
    InspectorOperacionBulkForm,
    extra=10,
    can_delete=False,
)


# ── Per-operation configuration ─────────────────────────────────────────────────


@dataclass(frozen=True)
class OperacionBulkConfig:
    """Everything the bulk page and the XLSX template need for one operation."""

    titulo: str
    resource: type
    formset_class: type
    columns: tuple[str, ...]
    guidance: str
    filename: str
    #: (columna, descripción, obligatorio) — one entry per column.
    descripciones: tuple[tuple[str, str, str], ...]
    #: Realistic sample rows. They NEVER belong to the import sheet.
    ejemplos: tuple[tuple[str, ...], ...]


DELEGADO_BULK_CONFIG = OperacionBulkConfig(
    titulo="Alta masiva de Delegados de Operación",
    resource=DelegadoOperacionResource,
    formset_class=DelegadoOperacionBulkFormSet,
    columns=DELEGADO_OPERACION_IMPORT_COLUMNS,
    guidance=VIGENCIA_DELEGADOS_GUIDANCE,
    filename="plantilla_alta_masiva_delegados_operacion.xlsx",
    descripciones=(
        (
            "cip",
            "CIP del ingeniero. Debe existir en el registro CIP; si no existe, "
            "el sistema lo consulta y crea el perfil.",
            "Sí",
        ),
        (
            "municipalidad_codigo",
            "Código de la municipalidad asignada (p. ej. L1).",
            "Sí",
        ),
        ("tipo", "TITULAR o ALTERNO.", "Sí"),
        (
            "tipo_liquidacion_codigo",
            "Código del tipo de liquidación (p. ej. EDIFICACION).",
            "No",
        ),
        (
            "especialidad_nombre",
            "Nombre de la especialidad de revisión (p. ej. Ingeniería Civil).",
            "Sí",
        ),
        (
            "vigencia_inicio",
            "Inicio de la vigencia (AAAA-MM-DD).",
            "Sí",
        ),
        (
            "vigencia_fin",
            "Fin de la vigencia (AAAA-MM-DD). Vacío = vigencia abierta.",
            "No",
        ),
    ),
    ejemplos=(
        (
            "058975",
            "CERCADO DE LIMA",
            "TITULAR",
            "EDIFICACION",
            "Ingeniería Civil",
            "2026-09-01",
            "2027-08-31",
        ),
        (
            "158119",
            "CERCADO DE LIMA",
            "ALTERNO",
            "EDIFICACION",
            "Ingeniería Eléctrica y Mecánica Eléctrica",
            "2026-09-01",
            "2027-08-31",
        ),
        (
            "063986",
            "CERCADO DE LIMA",
            "TITULAR",
            "HABILITACION URBANA",
            "Ingeniería Civil",
            "2026-09-01",
            "2027-08-31",
        ),
        (
            "059197",
            "CERCADO DE LIMA",
            "ALTERNO",
            "HABILITACION URBANA",
            "Ingeniería Civil",
            "2026-09-01",
            "2027-08-31",
        ),
    ),
)

INSPECTOR_BULK_CONFIG = OperacionBulkConfig(
    titulo="Alta masiva de Inspectores de Operación",
    resource=InspectorOperacionResource,
    formset_class=InspectorOperacionBulkFormSet,
    columns=INSPECTOR_OPERACION_IMPORT_COLUMNS,
    guidance=VIGENCIA_INSPECTORES_GUIDANCE,
    filename="plantilla_alta_masiva_inspectores_operacion.xlsx",
    descripciones=(
        (
            "cip",
            "CIP del ingeniero. Debe existir en el registro CIP; si no existe, "
            "el sistema lo consulta y crea el perfil.",
            "Sí",
        ),
        ("categoria", "Categoría del inspector de operaciones: 1, 2, 3 o 4.", "Sí"),
        (
            "tipo_liquidacion_codigo",
            "Código del tipo de liquidación (p. ej. INSPECCION_OBRA).",
            "Sí",
        ),
        (
            "especialidad_nombre",
            "Nombre de la especialidad de revisión (p. ej. Ingeniería Civil).",
            "Sí",
        ),
        (
            "vigencia_inicio",
            "Inicio de la vigencia (AAAA-MM-DD).",
            "Sí",
        ),
        (
            "vigencia_fin",
            "Fin de la vigencia (AAAA-MM-DD). Vacío = vigencia abierta.",
            "No",
        ),
    ),
    ejemplos=(
        (
            "091468",
            "1",
            "EDIFICACION",
            "Ingeniería Civil",
            "2026-08-01",
            "2027-07-31",
        ),
        (
            "174992",
            "2",
            "EDIFICACION",
            "Ingeniería Civil",
            "2026-08-01",
            "2027-07-31",
        ),
        (
            "062895",
            "3",
            "HABILITACION URBANA",
            "Ingeniería Civil",
            "2026-08-01",
            "2027-07-31",
        ),
        (
            "016932",
            "4",
            "EDIFICACIONES",
            "Ingeniería Sanitaria",
            "2026-08-01",
            "2027-07-31",
        ),
    ),
)
