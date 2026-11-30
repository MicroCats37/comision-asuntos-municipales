"""Admin views for the bulk (alta masiva) entry of the operations.

Two pages are exposed — one for ``DelegadoOperacion`` and one for
``InspectorOperacion``. Both:

* render a multi-row formset whose columns mirror the logical columns of the
  corresponding import Resource;
* feed the collected rows to that very Resource through a ``tablib.Dataset``
  (no import rule is reimplemented here);
* are atomic: if any row fails, nothing is written.

The single-object "add" form of both admins stays disabled
(``has_add_permission() -> False``): operations can only be created through
the Excel import or through this controlled grid.
"""

from django.contrib import messages
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import path, reverse

from modules.liquidaciones.admin.forms_operaciones_bulk import OperacionBulkConfig
from modules.liquidaciones.admin.operaciones_bulk_plantilla import (
    XLSX_CONTENT_TYPE,
    build_plantilla_xlsx,
)

TEMPLATE_GRILLA = "admin/liquidaciones/operacion_bulk.html"
TEMPLATE_CHANGELIST = "admin/liquidaciones/operacion_change_list.html"


class OperacionBulkError(Exception):
    """Raised to roll back a bulk submission that produced row errors."""

    def __init__(self, errores: dict[int, list[str]]):
        super().__init__("La carga masiva contiene filas con error.")
        self.errores = errores


def build_dataset(columns, filas):
    """Build the ``tablib.Dataset`` consumed by the import Resource."""
    from tablib import Dataset

    dataset = Dataset(headers=list(columns))
    for fila in filas:
        dataset.append([fila[columna] for columna in columns])
    return dataset


def collect_row_errors(result, indices: list[int]) -> dict[int, list[str]]:
    """Map the import errors back to the grid rows that produced them.

    ``result.rows`` is positional: row ``i`` of the result corresponds to row
    ``i`` of the dataset, which in turn corresponds to the form at index
    ``indices[i]`` of the formset.
    """
    errores: dict[int, list[str]] = {}
    for posicion, row_result in enumerate(result.rows):
        if posicion >= len(indices):
            break
        mensajes: list[str] = []
        if row_result.validation_error is not None:
            mensajes.extend(row_result.validation_error.messages)
        for error in row_result.errors:
            mensajes.append(str(error.error))
        if mensajes:
            errores.setdefault(indices[posicion], []).extend(mensajes)
    return errores


class OperacionBulkAdminMixin:
    """Adds the bulk grid and the XLSX template download to a ModelAdmin."""

    #: Per-operation configuration (formset, columns, guidance, examples).
    bulk_config: OperacionBulkConfig = None
    #: URL names (inside the ``admin`` namespace).
    bulk_url_name: str = ""
    bulk_plantilla_url_name: str = ""

    # ``import_export`` picks the changelist template from this attribute; the
    # default one is replaced to add the bulk entry links while keeping the
    # Excel import/export buttons.
    import_export_change_list_template = TEMPLATE_CHANGELIST

    # ── URLs ────────────────────────────────────────────────────────────────

    def get_urls(self):
        return [
            path(
                "bulk/",
                self.admin_site.admin_view(self.bulk_view),
                name=self.bulk_url_name,
            ),
            path(
                "bulk/plantilla/",
                self.admin_site.admin_view(self.bulk_plantilla_view),
                name=self.bulk_plantilla_url_name,
            ),
        ] + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        extra_context = dict(extra_context or {})
        extra_context["bulk_url"] = reverse(f"admin:{self.bulk_url_name}")
        extra_context["bulk_plantilla_url"] = reverse(
            f"admin:{self.bulk_plantilla_url_name}"
        )
        return super().changelist_view(request, extra_context)

    # ── Views ───────────────────────────────────────────────────────────────

    def bulk_view(self, request):
        config = self.bulk_config
        formset_class = config.formset_class
        formset = formset_class(request.POST if request.method == "POST" else None)
        errores_fila: dict[int, list[str]] = {}
        resumen = None

        if request.method == "POST" and formset.is_valid():
            indices, filas = self._collect_rows(formset)
            if filas:
                try:
                    with transaction.atomic():
                        result = config.resource().import_data(
                            build_dataset(config.columns, filas),
                            dry_run=False,
                            raise_errors=False,
                            use_transactions=True,
                            rollback_on_validation_errors=True,
                        )
                        errores_fila = collect_row_errors(result, indices)
                        if errores_fila:
                            # Any failed row invalidates the whole submission:
                            # the exception leaves the atomic block and nothing
                            # is persisted.
                            raise OperacionBulkError(errores_fila)
                except OperacionBulkError as exc:
                    errores_fila = exc.errores
                except DatabaseError as exc:
                    # A constraint violation raised outside the row loop still
                    # rolls the transaction back; it is reported as a grid error.
                    errores_fila = dict(errores_fila)
                    errores_fila.setdefault(-1, []).append(
                        f"Error de base de datos: {exc}"
                    )
                else:
                    resumen = dict(result.totals)
                    messages.success(
                        request,
                        "Operaciones registradas: "
                        f"{resumen.get('new', 0)} creadas, "
                        f"{resumen.get('update', 0)} actualizadas, "
                        f"{resumen.get('skip', 0)} sin cambios.",
                    )
                    formset = formset_class()

        context = {
            **self.admin_site.each_context(request),
            "title": config.titulo,
            "opts": self.model._meta,
            "formset": formset,
            "columnas": self._columnas(formset),
            "guidance": config.guidance,
            "filas": [
                {"form": form, "errores": errores_fila.get(indice, [])}
                for indice, form in enumerate(formset.forms)
            ],
            "errores": errores_fila,
            "resumen": resumen,
            "bulk_url": reverse(f"admin:{self.bulk_url_name}"),
            "bulk_plantilla_url": reverse(f"admin:{self.bulk_plantilla_url_name}"),
            "changelist_url": reverse(
                f"admin:{self.opts.app_label}_{self.opts.model_name}_changelist"
            ),
        }
        return render(request, TEMPLATE_GRILLA, context)

    def bulk_plantilla_view(self, request):
        config = self.bulk_config
        response = HttpResponse(
            build_plantilla_xlsx(config),
            content_type=XLSX_CONTENT_TYPE,
        )
        response["Content-Disposition"] = f'attachment; filename="{config.filename}"'
        return response

    # ── Helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _collect_rows(formset) -> tuple[list[int], list[dict[str, str]]]:
        """Return the indexes and the import rows of the non-blank forms."""
        indices: list[int] = []
        filas: list[dict[str, str]] = []
        for indice, form in enumerate(formset.forms):
            # An untouched extra form has no cleaned data: blank rows are
            # ignored, exactly like the Excel importer ignores empty rows.
            if not form.cleaned_data:
                continue
            indices.append(indice)
            filas.append(form.to_row())
        return indices, filas

    @staticmethod
    def _columnas(formset) -> list[dict[str, str]]:
        """The grid columns, taken from the form fields (in form order)."""
        if not formset.forms:
            return []
        return [
            {"name": name, "label": field.label}
            for name, field in formset.forms[0].fields.items()
        ]
