"""XLSX template builder for the bulk-operation admin entry.

The workbook has two sheets:

* ``Plantilla`` — the import sheet. It contains **only** the exact importer
  headers on the first row and **no data rows at all**, so a template that is
  uploaded as-is imports nothing and the sample data can never leak into the
  database.
* ``Ejemplo y notas`` — the reference sheet. It carries realistic example
  rows, the description of every column and the (non-blocking) guidance about
  the usual validity period.
"""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from modules.entidades.domain.models.municipalidad import Municipalidad
from modules.liquidaciones.admin.forms_operaciones_bulk import OperacionBulkConfig
from modules.liquidaciones.domain.models import TipoLiquidacion
from modules.usuarios.domain.models.perfil_ingeniero import EspecialidadRevision

XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

HOJA_PLANTILLA = "Plantilla"
HOJA_EJEMPLO = "Ejemplo y notas"
HOJA_CATALOGOS = "Catálogos"

_ENCABEZADO_FILL = PatternFill("solid", fgColor="D9E2F3")
_ENCABEZADO_FONT = Font(bold=True)
_TITULO_FONT = Font(bold=True)


def _escribir_encabezados(hoja, columnas, fila=1):
    """Write the header row and return the column indexes."""
    for indice, columna in enumerate(columnas, start=1):
        celda = hoja.cell(row=fila, column=indice, value=columna)
        celda.font = _ENCABEZADO_FONT
        celda.fill = _ENCABEZADO_FILL
        celda.alignment = Alignment(horizontal="center")
    return list(range(1, len(columnas) + 1))


def _ajustar_ancho(hoja, anchos):
    for indice, ancho in enumerate(anchos, start=1):
        hoja.column_dimensions[get_column_letter(indice)].width = ancho


def _escribir_catalogos(hoja) -> None:
    """Write the current reference values accepted by the bulk importer."""
    hoja["A1"] = (
        "CATÁLOGOS VIGENTES — copie estos valores en la hoja «Plantilla»; "
        "no suba esta hoja al importador."
    )
    hoja["A1"].font = _TITULO_FONT

    secciones = (
        (
            "Municipalidades",
            ("municipalidad_codigo", "nombre"),
            Municipalidad.objects.order_by("codigo").values_list("codigo", "nombre"),
        ),
        (
            "Especialidades de revisión",
            ("especialidad_nombre",),
            EspecialidadRevision.objects.order_by("nombre").values_list("nombre"),
        ),
        (
            "Tipos de liquidación",
            ("tipo_liquidacion_codigo", "nombre"),
            TipoLiquidacion.objects.order_by("codigo").values_list("codigo", "nombre"),
        ),
    )

    fila = 3
    for titulo, encabezados, valores in secciones:
        hoja.cell(row=fila, column=1, value=titulo).font = _TITULO_FONT
        fila += 1
        _escribir_encabezados(hoja, encabezados, fila=fila)
        fila += 1
        for valor in valores:
            for indice, celda in enumerate(valor, start=1):
                hoja.cell(row=fila, column=indice, value=celda)
            fila += 1
        fila += 1

    _ajustar_ancho(hoja, [32, 60])


def build_plantilla_xlsx(config: OperacionBulkConfig) -> bytes:
    """Return the XLSX template of ``config`` as bytes."""
    libro = Workbook()

    # ── Hoja de importación: sólo encabezados ────────────────────────────────
    plantilla = libro.active
    plantilla.title = HOJA_PLANTILLA
    _escribir_encabezados(plantilla, config.columns)
    plantilla.freeze_panes = "A2"
    _ajustar_ancho(plantilla, [18] * len(config.columns))

    # ── Hoja de referencia: ejemplos + notas ─────────────────────────────────
    notas = libro.create_sheet(HOJA_EJEMPLO)
    notas["A1"] = (
        "EJEMPLOS Y NOTAS — esta hoja NO se importa. "
        "La hoja «Plantilla» es la única que debe subirse al importador."
    )
    notas["A1"].font = _TITULO_FONT

    fila = 3
    notas.cell(row=fila, column=1, value="Filas de ejemplo (referencia, no importables)").font = _TITULO_FONT
    fila += 1
    _escribir_encabezados(notas, config.columns, fila=fila)
    fila += 1
    for ejemplo in config.ejemplos:
        for indice, valor in enumerate(ejemplo, start=1):
            notas.cell(row=fila, column=indice, value=valor)
        fila += 1

    fila += 1
    notas.cell(row=fila, column=1, value="Guía de vigencia").font = _TITULO_FONT
    fila += 1
    celda = notas.cell(row=fila, column=1, value=config.guidance)
    celda.alignment = Alignment(wrap_text=True, vertical="top")
    fila += 1
    notas.cell(
        row=fila,
        column=1,
        value=(
            "Esta guía es orientativa: no existe ninguna validación de fechas en el "
            "sistema, cualquier rango de vigencia se registra."
        ),
    )
    fila += 1
    notas.cell(
        row=fila,
        column=1,
        value=(
            "La importer valida, en cambio, que los períodos de una misma "
            "operación no se superpongan."
        ),
    )

    fila += 2
    notas.cell(row=fila, column=1, value="Descripción de las columnas").font = _TITULO_FONT
    fila += 1
    for indice, titulo in enumerate(("Columna", "Qué significa", "Obligatorio"), start=1):
        celda = notas.cell(row=fila, column=indice, value=titulo)
        celda.font = _ENCABEZADO_FONT
        celda.fill = _ENCABEZADO_FILL
    fila += 1
    for columna, descripcion, obligatorio in config.descripciones:
        notas.cell(row=fila, column=1, value=columna)
        notas.cell(row=fila, column=2, value=descripcion)
        notas.cell(row=fila, column=3, value=obligatorio)
        fila += 1

    _ajustar_ancho(notas, [26, 70, 14])

    catalogos = libro.create_sheet(HOJA_CATALOGOS)
    _escribir_catalogos(catalogos)

    buffer = BytesIO()
    libro.save(buffer)
    return buffer.getvalue()
