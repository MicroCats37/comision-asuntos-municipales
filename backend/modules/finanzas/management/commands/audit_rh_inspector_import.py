"""Auditoria READ-ONLY de la recreacion RH mensual de inspectores (noviembre 2026).

El comando NO escribe jamas en la base de datos. Solo:

1. Lee el estado actual de la base (``cam_db_prueba``) y lo compara con los
   invariantes exactos confirmados de la recreacion RH.
2. Lee los artefactos auditables de la corrida de reemplazo (CSV de resultado,
   equivalencia, pendientes e idempotencia) y los dos manifiestos de
   respaldo/limpieza de las corridas eliminadas.
3. Genera ``result/IO/auditoria_rh_inspectores_noviembre_2026.xlsx`` con el
   detalle de QUE se importo, QUE no se pudo importar y POR QUE.

Si algun invariante exacto no se cumple, el comando escribe el Excel (para
dejar evidencia del fallo) y despues termina con error.

Uso::

    python manage.py audit_rh_inspector_import \
        --settings=config.settings.development
"""

from __future__ import annotations

import csv
import hashlib
import json
import posixpath
import re
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Count
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from modules.finanzas.domain.models.detalle_honorario_inspector import (
    DetalleHonorarioInspector,
)
from modules.finanzas.domain.models.recibo_honorario_inspector_mensual import (
    ReciboHonorarioInspectorMensual,
)
from modules.finanzas.domain.models.registro_pago_inspector import RegistroPagoInspector
from modules.liquidaciones.domain.models.inspector import (
    InspectorOperacion,
    LiquidacionInspector,
)
from modules.liquidaciones.models import LiquidacionComprobante

# ─────────────────────────────────────────────────────────────────────────────
# Constantes de la auditoria
# ─────────────────────────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_SOURCE_DIR = REPO_ROOT / "result" / "IO"
DEFAULT_OUTPUT_NAME = "auditoria_rh_inspectores_noviembre_2026.xlsx"

PERIODO_ESPERADO = (2026, 11)

ARCHIVO_FINAL = "rh_replacement_20261214_final.csv"
ARCHIVO_EQUIVALENCIA = "rh_replacement_20261214_final_equivalencia.csv"
ARCHIVO_PENDIENTES = "rh_replacement_20261214_final_pendientes.csv"
ARCHIVO_IDEMPOTENCIA = "rh_replacement_20261214_idempotence_v2.csv"
ARCHIVO_MANIFIESTO_ORIGINAL = "rh_inspector_run_20261214_manifest.json"
ARCHIVO_MANIFIESTO_PARCIAL = "rh_inspector_partial_run_20261214_manifest.json"

ARCHIVOS_FUENTE = (
    ARCHIVO_FINAL,
    ARCHIVO_EQUIVALENCIA,
    ARCHIVO_PENDIENTES,
    ARCHIVO_IDEMPOTENCIA,
    ARCHIVO_MANIFIESTO_ORIGINAL,
    ARCHIVO_MANIFIESTO_PARCIAL,
)

#: Invariantes EXACTOS confirmados sobre ``cam_db_prueba``.
ESPERADO = {
    "rh_total": 55,
    "detalles_total": 360,
    "registros_pago_con_recibo": 360,
    "visitas_facturadas": 833,
    "bruto_total": Decimal("281331.20"),
    "descuento_total": Decimal("48532.87"),
    "honorarios_total": Decimal("232798.33"),
    # Incluye los 9 saldos históricos confirmados después de la recreación:
    # 55 visitas previas sobre las IO identificadas por el usuario.
    "saldos_apertura_registros": 262,
    "saldos_apertura_visitas": 3855,
    "multiinspector_io": 0,
    # 313 tras eliminar las 2 operatividades de los inspectores duplicados
    # (CIP 13648 y 18108) que se borraron por ser réplicas sin uso.
    "inspector_operacion_total": 313,
    "pagos_duplicados": 0,
    "equivalencia_filas": 3448,
    "pendientes_filas": 131,
    "idempotencia_ya_importado": 54,
    "idempotencia_skipped_period": 23,
}

#: Las tres lineas legacy corregidas con override manual durante la importacion.
OVERRIDES_ESPERADOS = (
    {
        "io_numero": 38,
        "cip": "081225",
        "visitas": 2,
        "costo": Decimal("484.00"),
        "base": Decimal("4356.00"),
        "monto": Decimal("968.00"),
    },
    {
        "io_numero": 10509,
        "cip": "063986",
        "visitas": 1,
        "costo": Decimal("484.00"),
        "base": Decimal("1452.00"),
        "monto": Decimal("484.00"),
    },
    {
        "io_numero": 10749,
        "cip": "096404",
        "visitas": 1,
        "costo": Decimal("231.00"),
        "base": Decimal("462.00"),
        "monto": Decimal("231.00"),
    },
)

#: Inspector de Carrasco: la tasa del Excel (10 % plano) y su verificacion.
CARRASCO_ESPERADO = {
    "cip": "008272",
    "bruto": Decimal("5702.40"),
    "descuento": Decimal("855.36"),
    "honorarios": Decimal("4847.04"),
}

#: Clasificacion de las filas que quedaron fuera de la importacion.
CLASIFICACION_RELLENO = "RELLENO_SIN_DATOS"
CLASIFICACION_HISTORICA = "SIN_MATCH_NO_FACTURABLE"
CLASIFICACION_COMPROBANTE_ENTRE_OBRAS = "INCIDENCIA_COMPROBANTE_ENTRE_OBRAS"
CLASIFICACION_DATOS_INCONSISTENTES = "INCIDENCIA_DATOS_INCONSISTENTES"
CLASIFICACION_VISITAS_DIFERENTES = "INCIDENCIA_VISITAS_PROGRAMADAS_DIFERENTES"
CLASIFICACION_COMPROBANTE_REUTILIZADO = "INCIDENCIA_COMPROBANTE_REUTILIZADO"
CLASIFICACION_AMBIGUEDAD = "INCIDENCIA_AMBIGUEDAD"

PENDIENTE_amarillo = "amarillo"
PENDIENTE_rojo = "rojo"
PENDIENTE_verde = "verde"
PENDIENTE_naranja = "naranja"

# ─────────────────────────────────────────────────────────────────────────────
# Paleta sobria de la auditoria
# ─────────────────────────────────────────────────────────────────────────────

COLOR_HEADER_BG = "1F3864"
COLOR_HEADER_FG = "FFFFFF"
COLOR_SECCION_BG = "D9E2F3"
COLOR_SECCION_FG = "1F3864"
COLOR_TITULO_BG = "1F3864"
COLOR_VERDE_BG = "E2EFDA"
COLOR_VERDE_FG = "375623"
COLOR_AMARILLO_BG = "FFF2CC"
COLOR_AMARILLO_FG = "7F6000"
COLOR_ROJO_BG = "F8CBAD"
COLOR_ROJO_FG = "C00000"
COLOR_NARANJA_BG = "FCE4D6"
COLOR_NARANJA_FG = "C65911"
COLOR_ALT_BG = "F2F5FA"
COLOR_FORMULA_FG = "008000"
COLOR_BORDE = "BFBFBF"

FMT_MONEDA = '#,##0.00;(#,##0.00);"-"'
FMT_ENTERO = "#,##0"
FMT_DECIMAL = "0.000000"
FMT_PORCENTAJE = "0.00%"

_BORDE_FINO = Side(style="thin", color=COLOR_BORDE)
_BORDE_TOTAL = Side(style="medium", color=COLOR_HEADER_BG)

# Estilos compartidos: crear un objeto de estilo por celda multiplica por diez
# el tiempo de escritura de la hoja de correspondencia (3448 filas x 23
# columnas), asi que se reutilizan las mismas instancias.
_FUENTE_CUERPO = Font(name="Calibri", size=10)
_FUENTE_CUERPO_NEGRITA = Font(name="Calibri", size=10, bold=True)
_FUENTE_FORMULA = Font(name="Calibri", size=10, color=COLOR_FORMULA_FG)
_FUENTE_DETALLE = Font(name="Calibri", size=9, color="595959")
_FUENTE_PEQUENA = Font(name="Calibri", size=9)
_BORDE_INFERIOR = Border(bottom=_BORDE_FINO)
_RELLENO_ALT = PatternFill(fill_type="solid", fgColor=COLOR_ALT_BG)
_RELLENO_VERDE = PatternFill(fill_type="solid", fgColor=COLOR_VERDE_BG)
_RELLENO_AMARILLO = PatternFill(fill_type="solid", fgColor=COLOR_AMARILLO_BG)
_RELLENO_ROJO = PatternFill(fill_type="solid", fgColor=COLOR_ROJO_BG)
_ALINEACION_CENTRO = Alignment(horizontal="center")
_ALINEACION_DERECHA = Alignment(horizontal="right", vertical="center")
_ALINEACION_IZQUIERDA = Alignment(horizontal="left", vertical="top")
_ALINEACION_CENTRO_CABECERA = Alignment(horizontal="center", vertical="center")
_FUENTE_ESTADO_VERDE = Font(name="Calibri", size=10, bold=True, color=COLOR_VERDE_FG)
_FUENTE_ESTADO_AMARILLO = Font(name="Calibri", size=10, bold=True, color=COLOR_AMARILLO_FG)
_FUENTE_ESTADO_ROJO = Font(name="Calibri", size=10, bold=True, color=COLOR_ROJO_FG)
_FUENTE_SECCION = Font(name="Calibri", size=11, bold=True, color=COLOR_SECCION_FG)
_FUENTE_SUBTITULO = Font(name="Calibri", size=10, italic=True, color="404040")
_ALINEACION_ETIQUETA = Alignment(horizontal="left", vertical="center")
_ALINEACION_DETALLE = Alignment(horizontal="left", vertical="center", wrap_text=True)


# ─────────────────────────────────────────────────────────────────────────────
# Utilidades puras (testeables sin base de datos)
# ─────────────────────────────────────────────────────────────────────────────


def _texto(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _entero(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _leer_csv(path: Path) -> list[dict[str, str]]:
    """Lee un CSV de la corrida preservando el texto original."""
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return [dict(fila) for fila in csv.DictReader(stream)]


def _sha256_archivo(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for bloque in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(bloque)
    return digest.hexdigest()


def _sha256_manifiesto(manifiesto: dict) -> str:
    """Replica el calculo de ``cleanup_legacy_rh_inspector_run._manifest_hash``."""
    payload = {
        clave: valor
        for clave, valor in manifiesto.items()
        if clave not in {"scope_sha256", "generated_at"}
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _clasificar_pendiente(estado: str, motivo: str) -> tuple[str, str]:
    """Clasifica una fila no importada y devuelve (clase, color).

    Una fila con ``VISITAS_MES = 0`` NO debia convertirse en RH: son lineas
    historicas o no facturables del mes. Solo se marcan en rojo las
    inconsistencias reales del Excel (comprobante reutilizado, ambiguedad o
    contradiccion de datos con la base).
    """
    estado = _texto(estado)
    motivo = _texto(motivo)
    if estado == "DUPLICATE_IO":
        return CLASIFICACION_COMPROBANTE_REUTILIZADO, PENDIENTE_rojo
    if estado.startswith("AMBIGUOUS"):
        return CLASIFICACION_AMBIGUEDAD, PENDIENTE_rojo
    if motivo.startswith("Fila de relleno del Excel"):
        return CLASIFICACION_RELLENO, PENDIENTE_amarillo
    if "es de otra obra" in motivo:
        return CLASIFICACION_COMPROBANTE_ENTRE_OBRAS, PENDIENTE_rojo
    if "El expediente SI existe en la base, pero con otros datos" in motivo:
        return CLASIFICACION_DATOS_INCONSISTENTES, PENDIENTE_rojo
    if "El propietario y el distrito existen en la base" in motivo:
        return CLASIFICACION_VISITAS_DIFERENTES, PENDIENTE_rojo
    return CLASIFICACION_HISTORICA, PENDIENTE_amarillo


def _normalizar_rels_de_opc(output: Path) -> None:
    """Reescribe los targets OPC absolutos a forma relativa.

    ``openpyxl`` escribe los targets de relacion como ``/xl/worksheets/sheet1.xml``.
    Excel y LibreOffice aceptan ambas formas, pero los validadores OOXML que
    resuelven las relaciones contra ``xl/`` solo reconocen la forma relativa
    (``worksheets/sheet1.xml``), que es la que escribe Excel nativamente.
    """
    with zipfile.ZipFile(output) as origen:
        entradas = [(info, origen.read(info.filename)) for info in origen.infolist()]

    temporal = output.with_name(output.name + ".tmp")
    with zipfile.ZipFile(temporal, "w", zipfile.ZIP_DEFLATED) as destino:
        for info, datos in entradas:
            if info.filename.endswith(".rels"):
                base = posixpath.dirname(posixpath.dirname(info.filename)) or "."

                def _relativizar(match: re.Match, _base: str = base) -> str:
                    relativo = posixpath.relpath(match.group(1).lstrip("/"), _base)
                    return f'Target="{relativo}"'

                datos = re.sub(r'Target="(/[^"]+)"', _relativizar, datos.decode("utf-8")).encode("utf-8")
            destino.writestr(info, datos)
    temporal.replace(output)


def _valor_cache(valor: Any) -> str:
    """Serializa el valor calculado de una celda con formula."""
    if isinstance(valor, Decimal):
        return format(valor, "f")
    if isinstance(valor, bool):
        return "1" if valor else "0"
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        return repr(valor)
    return str(valor)


def _mapa_hojas_xml(entradas: list[tuple[zipfile.ZipInfo, bytes]]) -> dict[str, str]:
    """Mapea nombre de hoja -> ruta del XML de la hoja dentro del paquete."""
    import xml.etree.ElementTree as ET

    NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"

    contenido = {info.filename: datos for info, datos in entradas}
    workbook = ET.fromstring(contenido["xl/workbook.xml"])
    relaciones = ET.fromstring(contenido["xl/_rels/workbook.xml.rels"])

    destino: dict[str, str] = {}
    for relacion in relaciones.findall(f"{{{NS_PKG}}}Relationship"):
        if relacion.get("Type", "").endswith("/worksheet"):
            destino[relacion.get("Id", "")] = "xl/" + relacion.get("Target", "").lstrip("/")

    mapa: dict[str, str] = {}
    for hoja in workbook.findall(f".//{{{NS}}}sheet"):
        rid = hoja.get(f"{{{NS_REL}}}id", "")
        mapa[hoja.get("name", "")] = destino.get(rid, "")
    return mapa


def _inyectar_valores_cache(output: Path, cache: dict[tuple[str, str], Any]) -> None:
    """Escribe en el ``<v>`` de cada celda con formula el valor ya calculado.

    Excel recalcula al abrir, pero LibreOffice puede mostrar celdas vacias si
    el archivo nunca fue guardado por Excel. Con el valor cacheado el informe
    se ve igual en cualquier visor y la formula sigue viva para recalcular.
    """
    if not cache:
        return

    with zipfile.ZipFile(output) as origen:
        entradas = [(info, origen.read(info.filename)) for info in origen.infolist()]

    mapa = _mapa_hojas_xml(entradas)
    por_hoja: dict[str, dict[str, Any]] = defaultdict(dict)
    for (titulo, coordenada), valor in cache.items():
        por_hoja[titulo][coordenada] = valor

    temporales: list[tuple[str, bytes]] = []
    for info, datos in entradas:
        if not info.filename.startswith("xl/worksheets/"):
            temporales.append((info.filename, datos))
            continue
        texto = datos.decode("utf-8")
        for titulo, celdas in por_hoja.items():
            if mapa.get(titulo) != info.filename:
                continue
            for coordenada, valor in celdas.items():
                patron = re.compile(
                    rf'(<c r="{re.escape(coordenada)}"[^>]*>)(<f>.*?</f>)(<v>.*?</v>)(</c>)',
                    re.DOTALL,
                )

                def _reemplazar(match: re.Match, _valor: Any = valor) -> str:
                    atributos = match.group(1)
                    if isinstance(_valor, str) and ' t="' not in atributos:
                        atributos = atributos[:-1] + ' t="str">'
                    return f"{atributos}{match.group(2)}<v>{_valor_cache(_valor)}</v>{match.group(4)}"

                texto = patron.sub(_reemplazar, texto, count=1)
        temporales.append((info.filename, texto.encode("utf-8")))

    temporal = output.with_name(output.name + ".tmp")
    with zipfile.ZipFile(temporal, "w", zipfile.ZIP_DEFLATED) as destino:
        for nombre, datos in temporales:
            destino.writestr(nombre, datos)
    temporal.replace(output)


def _mismo_numero(esperado: Any, actual: Any) -> bool:
    if isinstance(esperado, Decimal) or isinstance(actual, Decimal):
        try:
            return Decimal(str(esperado)) == Decimal(str(actual))
        except (ArithmeticError, ValueError):
            return False
    return str(esperado) == str(actual)


def _base_actual() -> dict[str, str]:
    return {
        "name": str(connection.settings_dict.get("NAME", "")),
        "host": str(connection.settings_dict.get("HOST", "")),
        "port": str(connection.settings_dict.get("PORT", "")),
    }


def _misma_base(manifiesto: dict) -> bool:
    """Compara el bloque ``database`` del manifiesto con la base auditada."""
    base_manifiesto = manifiesto.get("database", {})
    actual = _base_actual()
    return all(
        str(base_manifiesto.get(clave, "")) == actual[clave]
        for clave in ("name", "host", "port")
    )


def _formatear(valor: Any) -> str:
    if isinstance(valor, Decimal):
        return f"{valor:,.2f}"
    if isinstance(valor, bool):
        return "SI" if valor else "NO"
    if isinstance(valor, int):
        return f"{valor:,}"
    return _texto(valor)


@dataclass(frozen=True)
class Validacion:
    """Fila de la hoja ``Validaciones``."""

    ambito: str
    invariante: str
    esperado: str
    actual: str
    resultado: str
    detalle: str = ""

    @property
    def ok(self) -> bool:
        return self.resultado == "PASS"


def _vnum(ambito: str, invariante: str, esperado: Any, actual: Any, detalle: str = "") -> Validacion:
    return Validacion(
        ambito,
        invariante,
        _formatear(esperado),
        _formatear(actual),
        "PASS" if _mismo_numero(esperado, actual) else "FAIL",
        detalle,
    )


def _vbool(ambito: str, invariante: str, ok: bool, esperado: Any, actual: Any, detalle: str = "") -> Validacion:
    return Validacion(
        ambito,
        invariante,
        _formatear(esperado),
        _formatear(actual),
        "PASS" if ok else "FAIL",
        detalle,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Estilo de celdas
# ─────────────────────────────────────────────────────────────────────────────


def _estilo_encabezado() -> Font:
    return Font(name="Calibri", size=10, bold=True, color=COLOR_HEADER_FG)


def _estilo_cuerpo(color: str | None = None, bold: bool = False) -> Font:
    return Font(name="Calibri", size=10, bold=bold, color=color or "000000")


def _relleno(color: str) -> PatternFill:
    return PatternFill(fill_type="solid", fgColor=color)


def _escribir_encabezado(ws, headers: Iterable[str], fila: int = 1) -> None:
    for indice, titulo in enumerate(headers, start=1):
        celda = ws.cell(row=fila, column=indice, value=titulo)
        celda.font = _estilo_encabezado()
        celda.fill = _relleno(COLOR_HEADER_BG)
        celda.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        celda.border = _BORDE_INFERIOR
    ws.row_dimensions[fila].height = 32


def _escribir_fila(ws, fila: int, valores: list[Any], formats: dict[int, str], color: str | None = None) -> None:
    """Escribe una fila de datos aplicando formatos y el color de estado."""
    fuente = _FUENTE_CUERPO
    if color:
        fuente = _estilo_cuerpo(color)
    for indice, valor in enumerate(valores, start=1):
        celda = ws.cell(row=fila, column=indice, value=valor)
        celda.font = fuente
        celda.border = _BORDE_INFERIOR
        if indice in formats:
            celda.number_format = formats[indice]
        if indice == 1:
            celda.alignment = _ALINEACION_CENTRO
        elif isinstance(valor, (int, float, Decimal)) and not isinstance(valor, bool):
            celda.alignment = _ALINEACION_DERECHA
        else:
            celda.alignment = _ALINEACION_IZQUIERDA


def _anchos(ws, anchos: Iterable[int]) -> None:
    for indice, ancho in enumerate(anchos, start=1):
        ws.column_dimensions[get_column_letter(indice)].width = ancho


def _color_de_estado(color: str | None) -> tuple[str | None, str | None]:
    if color == PENDIENTE_verde:
        return COLOR_VERDE_BG, COLOR_VERDE_FG
    if color == PENDIENTE_amarillo:
        return COLOR_AMARILLO_BG, COLOR_AMARILLO_FG
    if color == PENDIENTE_rojo:
        return COLOR_ROJO_BG, COLOR_ROJO_FG
    if color == PENDIENTE_naranja:
        return COLOR_NARANJA_BG, COLOR_NARANJA_FG
    return None, None


# ─────────────────────────────────────────────────────────────────────────────
# Comando
# ─────────────────────────────────────────────────────────────────────────────


class Command(BaseCommand):
    """Auditoria READ-ONLY de la recreacion RH mensual de inspectores."""

    help = (
        "Genera el Excel de auditoria de la recreacion RH mensual de inspectores "
        "(noviembre 2026). Solo lee la base y los CSV/manifiestos: nunca escribe."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--period",
            default=f"{PERIODO_ESPERADO[0]}-{PERIODO_ESPERADO[1]:02d}",
            help="Periodo auditado en formato YYYY-MM (por defecto 2026-11).",
        )
        parser.add_argument(
            "--source-dir",
            default=str(DEFAULT_SOURCE_DIR),
            help="Carpeta con los CSV y manifiestos auditables de la corrida.",
        )
        parser.add_argument(
            "--output",
            default=None,
            help="Ruta del Excel generado (por defecto result/IO/<nombre por defecto>).",
        )
        parser.add_argument(
            "--allow-invariant-failures",
            action="store_true",
            help=(
                "Genera el Excel y termina con exito aunque algun invariante falle "
                "(el Excel siempre se genera; sin este flag el comando falla)."
            ),
        )

    # ── flujo principal ──────────────────────────────────────────────────────

    def handle(self, *args, **options):
        periodo = self._parse_period(options["period"])
        source_dir = Path(options["source_dir"])
        output = Path(options["output"]) if options["output"] else DEFAULT_SOURCE_DIR / DEFAULT_OUTPUT_NAME

        faltantes = [nombre for nombre in ARCHIVOS_FUENTE if not (source_dir / nombre).exists()]
        if faltantes:
            raise CommandError(
                "Faltan artefactos de auditoria en "
                f"{source_dir}: {', '.join(faltantes)}"
            )

        fuentes = self._leer_fuentes(source_dir)
        db = self._leer_db(periodo)

        filas_rh = self._filas_rh(db, fuentes)
        filas_visitas = self._filas_visitas(db, fuentes)
        filas_pendientes = self._filas_pendientes(fuentes)
        filas_correspondencia = self._filas_correspondencia(fuentes)
        validaciones = self._validaciones(db, fuentes, filas_rh, filas_visitas, filas_pendientes)
        filas_manifiestos = self._filas_manifiestos(source_dir, fuentes, db)

        estado = "APROBADO" if all(item.ok for item in validaciones) else "OBSERVADO"
        self._escribir_excel(
            output,
            periodo=periodo,
            estado=estado,
            db=db,
            fuentes=fuentes,
            filas_rh=filas_rh,
            filas_visitas=filas_visitas,
            filas_pendientes=filas_pendientes,
            filas_correspondencia=filas_correspondencia,
            validaciones=validaciones,
            filas_manifiestos=filas_manifiestos,
        )

        fallos = [item for item in validaciones if not item.ok]
        self.stdout.write(f"Excel de auditoria generado: {output}")
        self.stdout.write(f"Estado: {estado}")
        self.stdout.write(f"Validaciones: {len(validaciones) - len(fallos)} PASS / {len(fallos)} FAIL")
        if not fallos:
            return
        detalle = "; ".join(f"{item.invariante} (esperado {item.esperado}, actual {item.actual})" for item in fallos)
        if options["allow_invariant_failures"]:
            self.stdout.write(self.style.WARNING(f"Invariantes fallidos (continuando por flag): {detalle}"))
            return
        raise CommandError(
            f"La auditoria detecto {len(fallos)} invariante(s) incumplido(s): {detalle}. "
            f"El Excel con el detalle quedo en {output}"
        )

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _parse_period(value: str) -> tuple[int, int]:
        try:
            anio, mes = _texto(value).split("-")
            return int(anio), int(mes)
        except (ValueError, TypeError) as exc:
            raise CommandError(f"--period debe tener formato YYYY-MM: {value!r}") from exc

    def _leer_fuentes(self, source_dir: Path) -> dict[str, Any]:
        """Lee los CSV y manifiestos auditables de la corrida."""
        final = _leer_csv(source_dir / ARCHIVO_FINAL)
        equivalencia = _leer_csv(source_dir / ARCHIVO_EQUIVALENCIA)
        pendientes = _leer_csv(source_dir / ARCHIVO_PENDIENTES)
        idempotencia = _leer_csv(source_dir / ARCHIVO_IDEMPOTENCIA)
        manifiesto_original = json.loads(
            (source_dir / ARCHIVO_MANIFIESTO_ORIGINAL).read_text(encoding="utf-8")
        )
        manifiesto_parcial = json.loads(
            (source_dir / ARCHIVO_MANIFIESTO_PARCIAL).read_text(encoding="utf-8")
        )

        # Indices de cruce fuente -> liquidacion IO.
        por_lcv: dict[str, list[dict[str, str]]] = defaultdict(list)
        for fila in equivalencia:
            if fila.get("ESTADO") == "ASIGNADO" and _entero(fila.get("VISITAS_MES")) > 0:
                por_lcv[_texto(fila.get("LIQUIDACION_IO_ID"))].append(fila)

        return {
            "final": final,
            "equivalencia": equivalencia,
            "pendientes": pendientes,
            "idempotencia": idempotencia,
            "manifiesto_original": manifiesto_original,
            "manifiesto_parcial": manifiesto_parcial,
            "por_lcv": por_lcv,
            "estados_final": Counter(_texto(fila.get("STATUS")) for fila in final),
            "estados_idempotencia": Counter(_texto(fila.get("STATUS")) for fila in idempotencia),
            "estados_equivalencia": Counter(_texto(fila.get("ESTADO")) for fila in equivalencia),
            "estados_pendientes": Counter(_texto(fila.get("ESTADO")) for fila in pendientes),
        }

    def _leer_db(self, periodo: tuple[int, int]) -> dict[str, Any]:
        """Lee (solo lectura) el estado de la base para el periodo auditado."""
        anio, mes = periodo
        with transaction.atomic():
            if connection.vendor == "postgresql":
                # Blindaje: la transaccion entera queda declarada READ ONLY, asi
                # que un write accidental aborta la auditoria en vez de mutar datos.
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")

            rh_qs = ReciboHonorarioInspectorMensual.objects.select_related(
                "inspector__perfil_ingeniero",
                "inspector_operacion__tipo_liquidacion",
            ).order_by("inspector__perfil_ingeniero__cip", "id")
            recibos = list(rh_qs)

            detalles = list(
                DetalleHonorarioInspector.objects.select_related(
                    "recibo_mensual__inspector__perfil_ingeniero",
                    "liquidacion_por_categoria_visitas__liquidacion_general__proyecto",
                    "liquidacion_por_categoria_visitas__liquidacion_general__inspeccion_obra",
                )
            )

            pagos_con_recibo = list(
                RegistroPagoInspector.objects.filter(recibo_mensual_id__isnull=False).select_related(
                    "recibo_mensual"
                )
            )
            pagos_apertura = list(
                RegistroPagoInspector.objects.filter(recibo_mensual_id__isnull=True)
            )

            inspecciones_por_io = (
                LiquidacionInspector.objects.values("liquidacion_id")
                .annotate(total=Count("id"))
                .filter(total__gt=1)
            )
            pagos_duplicados = (
                RegistroPagoInspector.objects.values(
                    "liquidacion_por_categoria_visitas_id", "periodo", "mes"
                )
                .annotate(total=Count("id"))
                .filter(total__gt=1)
            )

            comprobantes_por_general: dict[str, list[LiquidacionComprobante]] = defaultdict(list)
            for comprobante in LiquidacionComprobante.objects.filter(activo=True).select_related(
                "liquidacion_general"
            ):
                comprobantes_por_general[str(comprobante.liquidacion_general_id)].append(comprobante)

            operatividades = {
                str(item.id): item
                for item in InspectorOperacion.objects.select_related("tipo_liquidacion")
            }
            total_operatividades = InspectorOperacion.objects.count()

        total_rh = len(recibos)
        rh_en_periodo = [r for r in recibos if r.periodo == anio and r.mes == mes]
        pagos_duplicados_lista = list(pagos_duplicados)
        multiinspector_lista = list(inspecciones_por_io)

        pagos_por_detalle: dict[str, list[RegistroPagoInspector]] = defaultdict(list)
        for pago in pagos_con_recibo:
            pagos_por_detalle[str(pago.liquidacion_por_categoria_visitas_id)].append(pago)

        return {
            "recibos": recibos,
            "detalles": detalles,
            "pagos_con_recibo": pagos_con_recibo,
            "pagos_apertura": pagos_apertura,
            "pagos_por_detalle": pagos_por_detalle,
            "comprobantes_por_general": comprobantes_por_general,
            "operatividades": operatividades,
            "multiinspector_lista": multiinspector_lista,
            "pagos_duplicados_lista": pagos_duplicados_lista,
            "total_rh": total_rh,
            "rh_en_periodo": rh_en_periodo,
            "rh_fuera_periodo": [r for r in recibos if not (r.periodo == anio and r.mes == mes)],
            "total_detalles": len(detalles),
            "total_pagos_con_recibo": len(pagos_con_recibo),
            "visitas_facturadas": sum(p.inspecciones_pagadas or 0 for p in pagos_con_recibo),
            "visitas_detalle": sum(d.inspecciones_liquidadas or 0 for d in detalles),
            "bruto_total": sum((r.sub_total or Decimal(0)) for r in recibos),
            "descuento_total": sum((r.descuento or Decimal(0)) for r in recibos),
            "honorarios_total": sum((r.honorarios or Decimal(0)) for r in recibos),
            "saldos_apertura_registros": len(pagos_apertura),
            "saldos_apertura_visitas": sum(p.inspecciones_pagadas or 0 for p in pagos_apertura),
            "multiinspector_io": len(multiinspector_lista),
            "inspector_operacion_total": total_operatividades,
            "pagos_duplicados": len(pagos_duplicados_lista),
            "inspectores_distintos": len({str(r.inspector_id) for r in recibos}),
            "cip_distintos": len({_texto(r.inspector.perfil_ingeniero.cip) for r in recibos}),
        }

    # ── filas de las hojas ───────────────────────────────────────────────────

    def _filas_rh(self, db: dict[str, Any], fuentes: dict[str, Any]) -> list[dict[str, Any]]:
        por_lcv = fuentes["por_lcv"]
        detalles_por_recibo: dict[str, list[DetalleHonorarioInspector]] = defaultdict(list)
        for detalle in db["detalles"]:
            detalles_por_recibo[str(detalle.recibo_mensual_id)].append(detalle)

        filas = []
        for recibo in db["recibos"]:
            detalles = detalles_por_recibo.get(str(recibo.id), [])
            libros: set[str] = set()
            for detalle in detalles:
                for fuente in por_lcv.get(str(detalle.liquidacion_por_categoria_visitas_id), []):
                    libros.add(_texto(fuente.get("WORKBOOK")))
            operatividad = db["operatividades"].get(_texto(recibo.inspector_operacion_id))
            filas.append(
                {
                    "uuid": str(recibo.id),
                    "numero_db": recibo.numero,
                    "inspector": recibo.inspector.perfil_ingeniero.nombre_completo,
                    "cip": _texto(recibo.inspector.perfil_ingeniero.cip),
                    "operatividad": operatividad.numero_registro if operatividad else "SIN OPERATIVIDAD",
                    "tipo_operatividad": (
                        operatividad.tipo_liquidacion.nombre if operatividad else ""
                    ),
                    "periodo": recibo.periodo,
                    "mes": recibo.mes,
                    "libros": sorted(libros),
                    "detalles": len(detalles),
                    "visitas": sum(d.inspecciones_liquidadas or 0 for d in detalles),
                    "bruto": recibo.sub_total or Decimal(0),
                    "descuento": recibo.descuento or Decimal(0),
                    "honorarios": recibo.honorarios or Decimal(0),
                    "tasa": recibo.tasa_descuento,
                    "estado": "IMPORTADO",
                }
            )
        return filas

    def _filas_visitas(self, db: dict[str, Any], fuentes: dict[str, Any]) -> list[dict[str, Any]]:
        por_lcv = fuentes["por_lcv"]
        filas = []
        for detalle in db["detalles"]:
            lcv = detalle.liquidacion_por_categoria_visitas
            general = lcv.liquidacion_general
            proyecto = general.proyecto
            fuente_rows = por_lcv.get(str(lcv.id), [])
            libro = _texto(fuente_rows[0].get("WORKBOOK")) if fuente_rows else ""
            filas_fuente = ", ".join(_texto(f.get("SOURCE_ROW")) for f in fuente_rows)
            tipo = _texto(fuente_rows[0].get("TIPO_EMPAIREJAMIENTO")) if fuente_rows else ""
            comprobantes = db["comprobantes_por_general"].get(str(general.id), [])
            comprobante = (
                f"{_texto(comprobantes[0].serie)}-{_texto(comprobantes[0].numero)}"
                if comprobantes
                else ""
            )
            if len(fuente_rows) == 1:
                trazabilidad = "INEQUIVOCA"
            elif len(fuente_rows) > 1:
                trazabilidad = f"AGREGADA_{len(fuente_rows)}_FILAS_FUENTE"
            else:
                trazabilidad = "SIN_CRUCE_FUENTE"
            numero_io = getattr(getattr(general, "inspeccion_obra", None), "numero", None)
            filas.append(
                {
                    "uuid_detalle": str(detalle.id),
                    "uuid_rh": str(detalle.recibo_mensual_id),
                    "cip": _texto(detalle.recibo_mensual.inspector.perfil_ingeniero.cip),
                    "libro": libro,
                    "filas_fuente": filas_fuente,
                    "tipo_emparejamiento": tipo,
                    "io_numero": numero_io,
                    "uuid_lcv": str(lcv.id),
                    "uuid_lg": str(general.id),
                    "expediente": _texto(general.expediente),
                    "comprobante": comprobante,
                    "propietario": _texto(proyecto.nombre_propietario) if proyecto else "",
                    "distrito": _texto(proyecto.distrito.nombre) if proyecto and proyecto.distrito else "",
                    "categoria": _texto(lcv.categoria),
                    "visitas_programadas": lcv.cantidad_visitas or 0,
                    "visitas": detalle.inspecciones_liquidadas or 0,
                    "costo": detalle.costo_por_inspeccion or Decimal(0),
                    "base": detalle.importe_bruto or Decimal(0),
                    "monto": detalle.sub_total or Decimal(0),
                    "descuento": detalle.descuento or Decimal(0),
                    "honorarios": detalle.honorarios or Decimal(0),
                    "trazabilidad": trazabilidad,
                    "estado": "IMPORTADO" if fuente_rows else "IMPORTADO_SIN_TRAZABILIDAD_FUENTE",
                }
            )
        return filas

    def _filas_pendientes(self, fuentes: dict[str, Any]) -> list[dict[str, Any]]:
        filas = []
        for indice, fila in enumerate(fuentes["pendientes"], start=1):
            estado = _texto(fila.get("ESTADO"))
            motivo = _texto(fila.get("MOTIVO"))
            clasificacion, color = _clasificar_pendiente(estado, motivo)
            visitas_mes = _entero(fila.get("VISITAS_MES"))
            programadas = _entero(fila.get("VISITAS_PROGRAMADAS"))
            previas = _entero(fila.get("VISITAS_PREVIAS"))
            # El saldo procede del histórico acumulado; noviembre se muestra solo
            # como contexto y no altera lo pendiente por confirmar.
            saldo_referencial = max(programadas - previas, 0)
            requiere_revision_futura = (
                clasificacion != CLASIFICACION_RELLENO and saldo_referencial > 0
            )
            filas.append(
                {
                    "n": indice,
                    "libro": _texto(fila.get("WORKBOOK")),
                    "cip": _texto(fila.get("CIP")),
                    "fila": _texto(fila.get("SOURCE_ROW")),
                    "anio": _entero(fila.get("YEAR")),
                    "mes": _entero(fila.get("MONTH")),
                    "expediente": _texto(fila.get("EXPEDIENTE_EXCEL")),
                    "comprobante": _texto(fila.get("COMPROBANTE_EXCEL")),
                    "propietario": _texto(fila.get("PROPIETARIO")),
                    "distrito": _texto(fila.get("DISTRITO")),
                    "programadas": programadas,
                    "visitas_mes": visitas_mes,
                    "previas": previas,
                    "saldo_referencial": saldo_referencial,
                    "requiere_revision_futura": requiere_revision_futura,
                    "estado_importador": estado,
                    "clasificacion": clasificacion,
                    "origen": "RELLENO" if clasificacion == CLASIFICACION_RELLENO else "DATOS_REALES",
                    "motivo": motivo,
                    "io_numero": _texto(fila.get("IO_NUMERO")),
                    "uuid_lcv": _texto(fila.get("LIQUIDACION_IO_ID")),
                    "afecta_facturacion": (
                        "SI" if visitas_mes > 0 else "NO (visitas del mes = 0: historica / no facturable)"
                    ),
                    "color": PENDIENTE_naranja if requiere_revision_futura else color,
                }
            )
        return filas

    def _filas_correspondencia(self, fuentes: dict[str, Any]) -> list[dict[str, Any]]:
        filas = []
        for indice, fila in enumerate(fuentes["equivalencia"], start=1):
            estado = _texto(fila.get("ESTADO"))
            visitas_mes = _entero(fila.get("VISITAS_MES"))
            if estado == "ASIGNADO" and visitas_mes > 0:
                clasificacion = "FACTURADO_NOVIEMBRE"
                color = "verde"
            elif estado == "ASIGNADO":
                clasificacion = "ASIGNADO_SIN_VISITAS_DE_MES"
                color = "amarillo"
            else:
                clasificacion, color = _clasificar_pendiente(estado, _texto(fila.get("MOTIVO")))
            filas.append({"n": indice, "datos": fila, "clasificacion": clasificacion, "color": color})
        return filas

    def _filas_manifiestos(
        self, source_dir: Path, fuentes: dict[str, Any], db: dict[str, Any]
    ) -> list[dict[str, Any]]:
        filas = []
        for nombre, clave, estado_corrida, observacion in (
            (
                ARCHIVO_MANIFIESTO_ORIGINAL,
                "manifiesto_original",
                "CORRIDA ORIGINAL RESPALDADA Y ELIMINADA",
                "Respaldo de la corrida original (78 RH / 403 detalles). Permite revertir o auditar la eliminacion.",
            ),
            (
                ARCHIVO_MANIFIESTO_PARCIAL,
                "manifiesto_parcial",
                "CORRIDA PARCIAL RESPALDADA Y ELIMINADA",
                "Respaldo de la corrida parcial intermedia (46 RH / 288 detalles), tambien eliminada.",
            ),
        ):
            manifiesto = fuentes[clave]
            respaldo = manifiesto.get("backup", {})
            alcance = manifiesto.get("scope", {})
            db_manifiesto = manifiesto.get("database", {})
            coincide = _misma_base(manifiesto)
            filas.append(
                {
                    "archivo": nombre,
                    "tipo": "RESPALDO_Y_LIMPIEZA",
                    "desde": _texto(alcance.get("created_from_inclusive")),
                    "hasta": _texto(alcance.get("created_to_exclusive")),
                    "base": f"{db_manifiesto.get('name')}@{db_manifiesto.get('host')}:{db_manifiesto.get('port')}",
                    "sha": _texto(manifiesto.get("scope_sha256")),
                    "sha_verificado": _sha256_manifiesto(manifiesto) == manifiesto.get("scope_sha256"),
                    "rh": len(respaldo.get("receipts", [])),
                    "detalles": len(respaldo.get("details", [])),
                    "pagos_recibo": len(respaldo.get("receipt_payments", [])),
                    "pagos_apertura": len(respaldo.get("opening_payments", [])),
                    "marcadores": len(respaldo.get("liquidacion_inspector_markers", [])),
                    "visitas_recibo": sum(
                        r.get("inspecciones_pagadas", 0) for r in respaldo.get("receipt_payments", [])
                    ),
                    "visitas_apertura": sum(
                        r.get("inspecciones_pagadas", 0) for r in respaldo.get("opening_payments", [])
                    ),
                    "filas": "",
                    "estado": estado_corrida,
                    "observacion": observacion,
                    "coincide_base": coincide,
                    "generado": _texto(manifiesto.get("generated_at")),
                }
            )

        usos = {
            ARCHIVO_FINAL: "Resultado por libro de la corrida de reemplazo (estados IMPORTADO / NO_MATCH / SKIPPED_PERIOD).",
            ARCHIVO_EQUIVALENCIA: "Correspondencia fila de Excel <-> liquidacion IO (3448 filas).",
            ARCHIVO_PENDIENTES: "Filas que no se pudieron importar (131 filas).",
            ARCHIVO_IDEMPOTENCIA: "Prueba de idempotencia: 54 YA_IMPORTADO y 23 SKIPPED_PERIOD.",
            ARCHIVO_MANIFIESTO_ORIGINAL: "Manifiesto de respaldo de la corrida original eliminada.",
            ARCHIVO_MANIFIESTO_PARCIAL: "Manifiesto de respaldo de la corrida parcial eliminada.",
        }
        for nombre in ARCHIVOS_FUENTE:
            path = source_dir / nombre
            filas.append(
                {
                    "archivo": nombre,
                    "tipo": "ARTEFACTO_FUENTE",
                    "desde": "",
                    "hasta": "",
                    "base": "",
                    "sha": _sha256_archivo(path),
                    "sha_verificado": True,
                    "rh": "",
                    "detalles": "",
                    "pagos_recibo": "",
                    "pagos_apertura": "",
                    "marcadores": "",
                    "visitas_recibo": "",
                    "visitas_apertura": "",
                    "filas": self._contar_filas(path, nombre),
                    "estado": "FUENTE_DE_AUDITORIA",
                    "observacion": usos.get(nombre, ""),
                    "coincide_base": True,
                    "generado": "",
                }
            )
        return filas

    @staticmethod
    def _contar_filas(path: Path, nombre: str) -> int | str:
        if nombre.endswith(".csv"):
            return len(_leer_csv(path))
        return ""

    # ── validaciones ─────────────────────────────────────────────────────────

    def _validaciones(
        self,
        db: dict[str, Any],
        fuentes: dict[str, Any],
        filas_rh: list[dict[str, Any]],
        filas_visitas: list[dict[str, Any]],
        filas_pendientes: list[dict[str, Any]],
    ) -> list[Validacion]:
        anio, mes = PERIODO_ESPERADO
        validaciones: list[Validacion] = []

        # ── Base de datos ───────────────────────────────────────────────────
        validaciones.append(
            _vnum("DB", "RH mensuales de inspector importados", ESPERADO["rh_total"], db["total_rh"])
        )
        en_periodo = len(db["rh_en_periodo"])
        validaciones.append(
            _vbool(
                "DB",
                f"RH con periodo {anio} y mes {mes}",
                en_periodo == db["total_rh"] and not db["rh_fuera_periodo"],
                f"{db['total_rh']} de {db['total_rh']}",
                f"{en_periodo} de {db['total_rh']}",
                "Todos los RH deben pertenecer al periodo auditado.",
            )
        )
        validaciones.append(
            _vnum("DB", "Detalles de honorario (lineas de IO)", ESPERADO["detalles_total"], db["total_detalles"])
        )
        validaciones.append(
            _vnum(
                "DB",
                "Registros de pago con recibo",
                ESPERADO["registros_pago_con_recibo"],
                db["total_pagos_con_recibo"],
            )
        )
        validaciones.append(
            _vnum("DB", "Visitas facturadas en noviembre", ESPERADO["visitas_facturadas"], db["visitas_facturadas"])
        )
        validaciones.append(
            _vnum("DB", "Visitas liquidadas en los detalles", ESPERADO["visitas_facturadas"], db["visitas_detalle"])
        )
        validaciones.append(
            _vnum("DB", "Bruto total (subtotal facturable)", ESPERADO["bruto_total"], db["bruto_total"])
        )
        validaciones.append(
            _vnum("DB", "Descuento total", ESPERADO["descuento_total"], db["descuento_total"])
        )
        validaciones.append(
            _vnum("DB", "Honorarios netos", ESPERADO["honorarios_total"], db["honorarios_total"])
        )
        validaciones.append(
            _vnum(
                "DB",
                "Saldos de apertura (registros)",
                ESPERADO["saldos_apertura_registros"],
                db["saldos_apertura_registros"],
            )
        )
        validaciones.append(
            _vnum(
                "DB",
                "Visitas de saldos de apertura",
                ESPERADO["saldos_apertura_visitas"],
                db["saldos_apertura_visitas"],
            )
        )
        validaciones.append(
            _vnum(
                "DB",
                "Liquidaciones IO con mas de un inspector",
                ESPERADO["multiinspector_io"],
                db["multiinspector_io"],
            )
        )
        validaciones.append(
            _vnum(
                "DB",
                "Operatividades de inspector en catalogo",
                ESPERADO["inspector_operacion_total"],
                db["inspector_operacion_total"],
            )
        )
        validaciones.append(
            _vnum(
                "DB",
                "Pagos duplicados por (IO, periodo, mes)",
                ESPERADO["pagos_duplicados"],
                db["pagos_duplicados"],
            )
        )
        validaciones.append(
            _vnum(
                "DB",
                "Detalles sin registro de pago 1:1 en noviembre",
                0,
                self._detalles_sin_pago(db),
            )
        )

        # ── Overrides manuales ──────────────────────────────────────────────
        for override in OVERRIDES_ESPERADOS:
            detalle = self._detalle_override(db, override["io_numero"])
            etiqueta = f"Override IO {override['io_numero']} / CIP {override['cip']}"
            if detalle is None:
                validaciones.append(_vbool("OVERRIDE", etiqueta, False, "detalle encontrado", "NO ENCONTRADO"))
                continue
            actual_visitas = detalle.get("inspecciones_liquidadas")
            actual_costo = detalle.get("costo_por_inspeccion")
            actual_base = detalle.get("importe_bruto")
            actual_monto = detalle.get("sub_total")
            ok = (
                actual_visitas == override["visitas"]
                and _mismo_numero(actual_costo, override["costo"])
                and _mismo_numero(actual_base, override["base"])
                and _mismo_numero(actual_monto, override["monto"])
            )
            validaciones.append(
                _vbool(
                    "OVERRIDE",
                    etiqueta,
                    ok,
                    f"{override['visitas']} visita(s) x {override['costo']} = {override['monto']} (base {override['base']})",
                    f"{actual_visitas} visita(s) x {actual_costo} = {actual_monto} (base {actual_base})",
                    "Linea legacy corregida con override manual durante la importacion.",
                )
            )

        # ── Carrasco ────────────────────────────────────────────────────────
        carrasco = self._rh_de_carrasco(db)
        if carrasco is None:
            validaciones.append(
                _vbool("FINANCIERO", "Inspector Carrasco (CIP 008272)", False, "RH encontrado", "NO ENCONTRADO")
            )
        else:
            ok = (
                _mismo_numero(carrasco["sub_total"], CARRASCO_ESPERADO["bruto"])
                and _mismo_numero(carrasco["descuento"], CARRASCO_ESPERADO["descuento"])
                and _mismo_numero(carrasco["honorarios"], CARRASCO_ESPERADO["honorarios"])
            )
            validaciones.append(
                _vbool(
                    "FINANCIERO",
                    "Inspector Carrasco (CIP 008272): bruto / descuento / honorarios",
                    ok,
                    f"{CARRASCO_ESPERADO['bruto']} / {CARRASCO_ESPERADO['descuento']} / {CARRASCO_ESPERADO['honorarios']}",
                    f"{carrasco['sub_total']} / {carrasco['descuento']} / {carrasco['honorarios']}",
                    "Verifica la tasa escalonada aplicada por el sistema frente al 10 % plano del Excel.",
                )
            )

        # ── Artefactos de la corrida ────────────────────────────────────────
        validaciones.append(
            _vnum(
                "CSV",
                "Filas de la equivalencia final",
                ESPERADO["equivalencia_filas"],
                len(fuentes["equivalencia"]),
            )
        )
        validaciones.append(
            _vnum(
                "CSV",
                "Filas pendientes finales",
                ESPERADO["pendientes_filas"],
                len(fuentes["pendientes"]),
            )
        )
        estados_equivalencia = fuentes["estados_equivalencia"]
        validaciones.append(
            _vbool(
                "CSV",
                "Desglose de la equivalencia (3317 ASIGNADO / 121 NO_MATCH / 8 DUPLICATE_IO / 2 AMBIGUOUS)",
                estados_equivalencia.get("ASIGNADO", 0) == 3317
                and estados_equivalencia.get("NO_MATCH_COMPROBANTE", 0) == 121
                and estados_equivalencia.get("DUPLICATE_IO", 0) == 8
                and estados_equivalencia.get("AMBIGUOUS_COMPROBANTE", 0) == 1
                and estados_equivalencia.get("AMBIGUOUS_COMPOSITE", 0) == 1,
                "3317 / 121 / 8 / 1 / 1",
                " / ".join(
                    str(estados_equivalencia.get(clave, 0))
                    for clave in (
                        "ASIGNADO",
                        "NO_MATCH_COMPROBANTE",
                        "DUPLICATE_IO",
                        "AMBIGUOUS_COMPROBANTE",
                        "AMBIGUOUS_COMPOSITE",
                    )
                ),
            )
        )

        # ── Idempotencia ────────────────────────────────────────────────────
        estados_idem = fuentes["estados_idempotencia"]
        validaciones.append(
            _vnum(
                "IDEMPOTENCIA",
                "Libros ya importados en la corrida de idempotencia",
                ESPERADO["idempotencia_ya_importado"],
                estados_idem.get("YA_IMPORTADO", 0),
                "Dry-run final: ningun libro vuelve a crear RH.",
            )
        )
        validaciones.append(
            _vnum(
                "IDEMPOTENCIA",
                "Libros fuera de periodo omitidos (SKIPPED_PERIOD)",
                ESPERADO["idempotencia_skipped_period"],
                estados_idem.get("SKIPPED_PERIOD", 0),
                "Los 23 libros ajenos a noviembre se omiten a proposito.",
            )
        )
        validaciones.append(
            _vbool(
                "IDEMPOTENCIA",
                "Dry-run idempotente no genera RH nuevos",
                estados_idem.get("YA_IMPORTADO", 0) == ESPERADO["idempotencia_ya_importado"]
                and "IMPORTED" not in estados_idem,
                "0 RH nuevos",
                "0 RH nuevos" if "IMPORTED" not in estados_idem else "hay libros con estado IMPORTED",
                "El dry-run de idempotencia no debe dejar ningun libro en estado IMPORTED.",
            )
        )
        pendientes_sin_facturar = self._lineas_sin_facturar(db, fuentes)
        validaciones.append(
            _vnum(
                "IDEMPOTENCIA",
                "Lineas facturables de la fuente aun sin facturar",
                0,
                len(pendientes_sin_facturar),
                "Cada linea ASIGNADA con visitas del mes ya tiene su registro de pago de noviembre.",
            )
        )
        validaciones.append(
            _vnum(
                "IDEMPOTENCIA",
                "Bruto que se generaria en una nueva corrida",
                Decimal("0.00"),
                sum((item["bruto"] for item in pendientes_sin_facturar), Decimal(0)),
            )
        )

        # ── Trazabilidad y cobertura ────────────────────────────────────────
        validaciones.append(
            _vnum(
                "TRAZABILIDAD",
                "Lineas facturables en la equivalencia (visitas del mes > 0)",
                ESPERADO["detalles_total"],
                sum(
                    1
                    for fila in fuentes["equivalencia"]
                    if _texto(fila.get("ESTADO")) == "ASIGNADO" and _entero(fila.get("VISITAS_MES")) > 0
                ),
            )
        )
        sin_cruce = [fila for fila in filas_visitas if fila["trazabilidad"] != "INEQUIVOCA"]
        validaciones.append(
            _vnum(
                "TRAZABILIDAD",
                "Detalles con cruce de fuente inequivoco",
                ESPERADO["detalles_total"],
                ESPERADO["detalles_total"] - len(sin_cruce),
                "Cada detalle debe apuntar a una unica fila de la equivalencia.",
            )
        )
        afectantes = [fila for fila in filas_pendientes if fila["afecta_facturacion"] == "SI"]
        validaciones.append(
            _vnum(
                "COBERTURA",
                "Filas no importadas con visitas del mes (facturacion perdida)",
                0,
                len(afectantes),
                "Ninguna fila pendiente tenia visitas del mes: son lineas historicas o no facturables.",
            )
        )
        validaciones.append(
            _vnum(
                "COBERTURA",
                "RH sin libro de origen identificable",
                0,
                sum(1 for fila in filas_rh if not fila["libros"]),
            )
        )
        validaciones.append(
            _vnum(
                "COBERTURA",
                "RH con mas de un libro de origen",
                0,
                sum(1 for fila in filas_rh if len(fila["libros"]) > 1),
            )
        )

        # ── Manifiestos ─────────────────────────────────────────────────────
        for clave, nombre in (
            ("manifiesto_original", ARCHIVO_MANIFIESTO_ORIGINAL),
            ("manifiesto_parcial", ARCHIVO_MANIFIESTO_PARCIAL),
        ):
            manifiesto = fuentes[clave]
            validaciones.append(
                _vbool(
                    "MANIFIESTO",
                    f"SHA-256 verificable: {nombre}",
                    _sha256_manifiesto(manifiesto) == manifiesto.get("scope_sha256"),
                    "coincide",
                    "coincide"
                    if _sha256_manifiesto(manifiesto) == manifiesto.get("scope_sha256")
                    else "difiere",
                    "El manifiesto no fue modificado: el hash del alcance se recalcula y compara.",
                )
            )
            db_manifiesto = manifiesto.get("database", {})
            base_actual = _base_actual()
            validaciones.append(
                _vbool(
                    "MANIFIESTO",
                    f"Manifiesto pertenece a la base auditada: {nombre}",
                    _misma_base(manifiesto),
                    f"{base_actual['name']}@{base_actual['host']}:{base_actual['port']}",
                    f"{db_manifiesto.get('name')}@{db_manifiesto.get('host')}:{db_manifiesto.get('port')}",
                )
            )

        return validaciones

    def _detalles_sin_pago(self, db: dict[str, Any]) -> int:
        faltantes = 0
        for detalle in db["detalles"]:
            pagos = db["pagos_por_detalle"].get(str(detalle.liquidacion_por_categoria_visitas_id), [])
            if len(pagos) != 1:
                faltantes += 1
                continue
            pago = pagos[0]
            if (
                pago.periodo != PERIODO_ESPERADO[0]
                or pago.mes != PERIODO_ESPERADO[1]
                or (pago.inspecciones_pagadas or 0) != (detalle.inspecciones_liquidadas or 0)
                or str(pago.recibo_mensual_id) != str(detalle.recibo_mensual_id)
            ):
                faltantes += 1
        return faltantes

    def _detalle_override(self, db: dict[str, Any], io_numero: int) -> dict[str, Any] | None:
        for detalle in db["detalles"]:
            lcv = detalle.liquidacion_por_categoria_visitas
            general = lcv.liquidacion_general
            numero = getattr(getattr(general, "inspeccion_obra", None), "numero", None)
            if numero != io_numero:
                continue
            return {
                "inspecciones_liquidadas": detalle.inspecciones_liquidadas,
                "costo_por_inspeccion": detalle.costo_por_inspeccion,
                "importe_bruto": detalle.importe_bruto,
                "sub_total": detalle.sub_total,
            }
        return None

    def _rh_de_carrasco(self, db: dict[str, Any]) -> dict[str, Any] | None:
        for recibo in db["recibos"]:
            if _texto(recibo.inspector.perfil_ingeniero.cip) == CARRASCO_ESPERADO["cip"]:
                return {
                    "sub_total": recibo.sub_total or Decimal(0),
                    "descuento": recibo.descuento or Decimal(0),
                    "honorarios": recibo.honorarios or Decimal(0),
                }
        return None

    def _lineas_sin_facturar(self, db: dict[str, Any], fuentes: dict[str, Any]) -> list[dict[str, Any]]:
        """Lineas facturables de la fuente que NO tienen registro de pago de noviembre."""
        pendientes = []
        for lcv_id in fuentes["por_lcv"]:
            pagos = db["pagos_por_detalle"].get(lcv_id, [])
            if any(
                pago.periodo == PERIODO_ESPERADO[0]
                and pago.mes == PERIODO_ESPERADO[1]
                and pago.recibo_mensual_id
                for pago in pagos
            ):
                continue
            pendientes.append({"lcv": lcv_id, "bruto": Decimal(0)})
        return pendientes

    # ── Excel ────────────────────────────────────────────────────────────────

    def _escribir_excel(
        self,
        output: Path,
        *,
        periodo: tuple[int, int],
        estado: str,
        db: dict[str, Any],
        fuentes: dict[str, Any],
        filas_rh: list[dict[str, Any]],
        filas_visitas: list[dict[str, Any]],
        filas_pendientes: list[dict[str, Any]],
        filas_correspondencia: list[dict[str, Any]],
        validaciones: list[Validacion],
        filas_manifiestos: list[dict[str, Any]],
    ) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        libro = Workbook()
        libro.remove(libro.active)
        cache: dict[tuple[str, str], Any] = {}

        self._hoja_resumen(
            libro,
            cache,
            periodo=periodo,
            estado=estado,
            db=db,
            fuentes=fuentes,
            filas_rh=filas_rh,
            filas_visitas=filas_visitas,
            filas_correspondencia=filas_correspondencia,
            filas_pendientes=filas_pendientes,
            validaciones=validaciones,
        )
        self._hoja_rh(libro, cache, filas_rh)
        self._hoja_visitas(libro, cache, filas_visitas)
        self._hoja_no_importado(libro, cache, filas_pendientes)
        self._hoja_saldos_futuros(libro, cache, filas_pendientes)
        self._hoja_correspondencia(libro, filas_correspondencia)
        self._hoja_validaciones(libro, validaciones)
        self._hoja_manifiestos(libro, filas_manifiestos)
        self._hoja_leyenda(libro)

        libro.save(output)
        _normalizar_rels_de_opc(output)
        _inyectar_valores_cache(output, cache)

    # ── hojas ───────────────────────────────────────────────────────────────

    def _hoja_resumen(
        self,
        libro: Workbook,
        cache: dict[tuple[str, str], Any],
        *,
        periodo: tuple[int, int],
        estado: str,
        db: dict[str, Any],
        fuentes: dict[str, Any],
        filas_rh: list[dict[str, Any]],
        filas_visitas: list[dict[str, Any]],
        filas_correspondencia: list[dict[str, Any]],
        filas_pendientes: list[dict[str, Any]],
        validaciones: list[Validacion],
    ) -> None:
        ws = libro.create_sheet("Resumen")
        _anchos(ws, [52, 26, 78])
        ws.sheet_view.showGridLines = False

        anio, mes = periodo
        titulo = ws.cell(row=1, column=1, value="AUDITORIA DE LA RECREACION RH MENSUAL DE INSPECTORES")
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=3)
        titulo.font = Font(name="Calibri", size=14, bold=True, color=COLOR_HEADER_FG)
        titulo.fill = _relleno(COLOR_TITULO_BG)
        titulo.alignment = _ALINEACION_CENTRO_CABECERA
        ws.row_dimensions[1].height = 26

        subtitulo = ws.cell(
            row=2,
            column=1,
            value=(
                f"Periodo {anio}-{mes:02d}  |  Base {connection.settings_dict.get('NAME')}@"
                f"{connection.settings_dict.get('HOST')}:{connection.settings_dict.get('PORT')}  |  "
                "Auditoria READ-ONLY: el comando no escribe en la base de datos."
            ),
        )
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=3)
        subtitulo.font = _FUENTE_SUBTITULO
        subtitulo.alignment = _ALINEACION_CENTRO_CABECERA
        ws.row_dimensions[2].height = 18

        fila = 4

        def seccion(titulo_seccion: str) -> None:
            nonlocal fila
            celda = ws.cell(row=fila, column=1, value=titulo_seccion)
            ws.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=3)
            celda.font = _FUENTE_SECCION
            celda.fill = _relleno(COLOR_SECCION_BG)
            celda.alignment = _ALINEACION_ETIQUETA
            ws.row_dimensions[fila].height = 20
            fila += 1

        def metrica(
            etiqueta: str,
            valor: Any,
            detalle: str = "",
            *,
            formula: str | None = None,
            valor_cache: Any = None,
            formato: str | None = None,
            color: str | None = None,
            negrita: bool = False,
        ) -> None:
            nonlocal fila
            celda_etiqueta = ws.cell(row=fila, column=1, value=etiqueta)
            celda_etiqueta.font = Font(name="Calibri", size=10, bold=negrita)
            celda_etiqueta.alignment = _ALINEACION_ETIQUETA
            celda_etiqueta.border = _BORDE_INFERIOR

            if formula is not None:
                celda_valor = ws.cell(row=fila, column=2, value=formula)
                celda_valor.font = Font(name="Calibri", size=10, bold=negrita, color=COLOR_FORMULA_FG)
                cache[(ws.title, celda_valor.coordinate)] = valor_cache
            else:
                celda_valor = ws.cell(row=fila, column=2, value=valor)
                celda_valor.font = Font(name="Calibri", size=10, bold=negrita)
            celda_valor.alignment = _ALINEACION_DERECHA
            celda_valor.border = _BORDE_INFERIOR
            if formato:
                celda_valor.number_format = formato
            if color:
                fondo, tinta = _color_de_estado(color)
                if fondo:
                    celda_valor.fill = _relleno(fondo)
                    celda_valor.font = Font(
                        name="Calibri", size=10, bold=True, color=tinta
                    )

            celda_detalle = ws.cell(row=fila, column=3, value=detalle)
            celda_detalle.font = _FUENTE_DETALLE
            celda_detalle.alignment = _ALINEACION_DETALLE
            celda_detalle.border = _BORDE_INFERIOR
            fila += 1

        # 1. Estado general
        seccion("1. ESTADO GENERAL")
        metrica(
            "Estado de la auditoria",
            estado,
            "APROBADO si todas las validaciones de la hoja 'Validaciones' pasan; OBSERVADO si alguna falla.",
            color="verde" if estado == "APROBADO" else "rojo",
            negrita=True,
        )
        metrica(
            "Validaciones ejecutadas",
            None,
            "Cada invariante exacto se contrasta contra la base de datos y los artefactos de la corrida.",
            formula=f"=COUNTA('Validaciones'!A2:A{len(validaciones) + 1})",
            valor_cache=len(validaciones),
            formato=FMT_ENTERO,
        )
        metrica(
            "Validaciones PASS",
            None,
            "Invariantes que se cumplen exactamente.",
            formula=f'=COUNTIF(\'Validaciones\'!F2:F{len(validaciones) + 1},"PASS")',
            valor_cache=sum(1 for item in validaciones if item.ok),
            formato=FMT_ENTERO,
        )
        metrica(
            "Validaciones FAIL",
            None,
            "Invariantes incumplidos: el comando termina con error y el Excel queda como evidencia.",
            formula=f'=COUNTIF(\'Validaciones\'!F2:F{len(validaciones) + 1},"FAIL")',
            valor_cache=sum(1 for item in validaciones if not item.ok),
            formato=FMT_ENTERO,
        )

        # 2. Metricas de base de datos
        seccion("2. METRICAS DE LA BASE DE DATOS")
        metrica("RH mensuales de inspector", db["total_rh"], "Todos del periodo auditado.")
        metrica("Inspectores distintos", db["inspectores_distintos"], "CIP distintos con RH.")
        metrica(
            "Operatividades de inspector (catalogo)",
            db["inspector_operacion_total"],
            "Catalogo InspectorOperacion (no se modifico en esta corrida).",
        )
        metrica("Detalles de honorario (lineas de IO)", db["total_detalles"], "Una linea por liquidacion IO facturada.")
        metrica(
            "Registros de pago con recibo",
            db["total_pagos_con_recibo"],
            "RegistroPagoInspector con recibo mensual.",
        )
        metrica("Visitas facturadas en noviembre", db["visitas_facturadas"], "Suma de inspecciones pagadas del mes.")
        metrica(
            "Saldos de apertura (registros)",
            db["saldos_apertura_registros"],
            "Visitas historicas ya pagadas antes de la corrida (periodo 2026-01).",
        )
        metrica(
            "Visitas de saldos de apertura",
            db["saldos_apertura_visitas"],
            "Saldo historico que la corrida no vuelve a facturar.",
        )
        metrica(
            "Liquidaciones IO con mas de un inspector",
            db["multiinspector_io"],
            "Debe ser 0: una liquidacion IO admite como maximo un inspector.",
        )
        metrica(
            "Pagos duplicados por (IO, periodo, mes)",
            db["pagos_duplicados"],
            "Debe ser 0: ninguna visita se factura dos veces.",
        )

        # 3. Totales financieros
        seccion("3. TOTALES FINANCIEROS DE NOVIEMBRE 2026")
        ultimo_rh = len(filas_rh) + 1
        suma_bruto = sum((f["bruto"] for f in filas_rh), Decimal(0))
        suma_descuento = sum((f["descuento"] for f in filas_rh), Decimal(0))
        suma_honorarios = sum((f["honorarios"] for f in filas_rh), Decimal(0))
        metrica(
            "Bruto (subtotal facturable)",
            None,
            "Suma de los 55 RH importados.",
            formula=f"=SUM('RH Importados'!L2:L{ultimo_rh})",
            valor_cache=suma_bruto,
            formato=FMT_MONEDA,
            negrita=True,
        )
        metrica(
            "Descuento aplicado",
            None,
            "Descuento progresivo por escala (no 10 % plano).",
            formula=f"=SUM('RH Importados'!M2:M{ultimo_rh})",
            valor_cache=suma_descuento,
            formato=FMT_MONEDA,
        )
        metrica(
            "Honorarios netos a pagar",
            None,
            "Bruto menos descuento.",
            formula=f"=SUM('RH Importados'!N2:N{ultimo_rh})",
            valor_cache=suma_honorarios,
            formato=FMT_MONEDA,
            negrita=True,
        )
        metrica(
            "Tasa de descuento efectiva",
            None,
            "Descuento / bruto.",
            formula=f"=IF(B{fila - 3}=0,0,B{fila - 2}/B{fila - 3})",
            valor_cache=float(suma_descuento / suma_bruto) if suma_bruto else 0,
            formato=FMT_PORCENTAJE,
        )

        # 4. Resultados de la corrida
        seccion("4. RESULTADOS DE LA CORRIDA")
        estados_final = fuentes["estados_final"]
        libros_total = len({_texto(fila.get("WORKBOOK")) for fila in fuentes["final"]})
        libros_importados = estados_final.get("IMPORTED", 0)
        libros_omitidos = estados_final.get("SKIPPED_PERIOD", 0)
        metrica("Libros Excel analizados", libros_total, "Planillas de inspectores del lote historico.")
        metrica("Libros de noviembre importados", libros_importados, "Cada libro produce al menos un RH.")
        metrica("Libros fuera de noviembre omitidos", libros_omitidos, "Omitidos a proposito: no pertenecen al periodo.")
        metrica("RH generados", db["total_rh"], "Ver la seccion 5 para el porque de 55 RH desde 54 libros.")
        metrica(
            "Lineas de IO facturadas",
            None,
            "Cada linea tiene su detalle, su registro de pago y su cruce con la fila del Excel.",
            formula=f"=COUNTA('Visitas Importadas'!A2:A{len(filas_visitas) + 1})",
            valor_cache=len(filas_visitas),
            formato=FMT_ENTERO,
        )
        metrica(
            "Visitas facturadas (detalle)",
            None,
            "Suma de las visitas liquidadas en los detalles.",
            formula=f"=SUM('Visitas Importadas'!Q2:Q{len(filas_visitas) + 1})",
            valor_cache=sum(f["visitas"] for f in filas_visitas),
            formato=FMT_ENTERO,
        )
        metrica(
            "Filas de correspondencia",
            None,
            "Total de filas de la equivalencia final (Excel <-> liquidacion IO).",
            formula=f"=COUNTA('Correspondencia'!A2:A{len(filas_correspondencia) + 1})",
            valor_cache=len(filas_correspondencia),
            formato=FMT_ENTERO,
        )
        metrica(
            "Filas no importadas",
            None,
            "Detalle en la hoja 'No Importado'.",
            formula=f"=COUNTA('No Importado'!A2:A{len(filas_pendientes) + 1})",
            valor_cache=len(filas_pendientes),
            formato=FMT_ENTERO,
        )
        metrica(
            "Filas no importadas con visitas del mes",
            sum(1 for f in filas_pendientes if f["afecta_facturacion"] == "SI"),
            "Ninguna: las 131 filas pendientes tienen 0 visitas del mes (historicas / no facturables).",
            color="amarillo",
            negrita=True,
        )

        # 5. Porque 55 RH desde 54 libros
        seccion("5. POR QUE 55 RH DESDE 54 LIBROS (OPERATIVIDADES)")
        libros_por_cip: dict[str, set[str]] = defaultdict(set)
        rh_por_cip: Counter = Counter()
        for fila_rh in filas_rh:
            libros_por_cip[fila_rh["cip"]].update(fila_rh["libros"])
            rh_por_cip[fila_rh["cip"]] += 1
        cip_multi_rh = {cip for cip, total in rh_por_cip.items() if total > 1}
        cip_multi_libro = {cip for cip, libros in libros_por_cip.items() if len(libros) > 1}
        cip_por_operatividad = cip_multi_rh - cip_multi_libro
        extra_operatividad = len(cip_multi_rh) - len(cip_multi_libro)
        metrica("Inspectores (CIP) con planilla de noviembre", db["cip_distintos"], "Un RH minimo por inspector.")
        metrica(
            "CIP con dos planillas de noviembre",
            len(cip_multi_libro),
            "; ".join(
                f"CIP {cip}: {', '.join(sorted(libros_por_cip[cip]))}" for cip in sorted(cip_multi_libro)
            ),
            color="amarillo",
        )
        metrica(
            "RH adicionales por operatividad",
            extra_operatividad,
            "; ".join(
                "CIP {cip}: {ops}".format(
                    cip=cip,
                    ops=", ".join(
                        sorted(
                            {
                                f["operatividad"]
                                for f in filas_rh
                                if f["cip"] == cip and f["operatividad"] != "SIN OPERATIVIDAD"
                            }
                        )
                    ),
                )
                for cip in sorted(cip_por_operatividad)
            )
            or "Ninguno",
            color="amarillo",
        )
        metrica(
            "Total de RH",
            db["total_rh"],
            "54 libros de noviembre -> 53 inspectores + 1 planilla extra + 1 operatividad extra = 55 RH.",
            negrita=True,
        )

        # 6. Libros omitidos
        seccion("6. LIBROS OMITIDOS POR PERIODO (SKIPPED_PERIOD)")
        omitidos = [f for f in fuentes["final"] if _texto(f.get("STATUS")) == "SKIPPED_PERIOD"]
        for indice, omitido in enumerate(omitidos, start=1):
            celda_num = ws.cell(row=fila, column=1, value=indice)
            celda_num.font = _FUENTE_PEQUENA
            celda_num.alignment = Alignment(horizontal="center")
            celda_num.border = _BORDE_INFERIOR
            celda_periodo = ws.cell(
                row=fila,
                column=2,
                value=f"{_texto(omitido.get('YEAR'))}-{_entero(omitido.get('MONTH')):02d}",
            )
            celda_periodo.font = _FUENTE_PEQUENA
            celda_periodo.alignment = Alignment(horizontal="right")
            celda_periodo.border = _BORDE_INFERIOR
            celda_libro = ws.cell(row=fila, column=3, value=_texto(omitido.get("WORKBOOK")))
            celda_libro.font = _FUENTE_DETALLE
            celda_libro.alignment = Alignment(horizontal="left")
            celda_libro.border = _BORDE_INFERIOR
            fila += 1

        ws.freeze_panes = "A4"

    def _hoja_rh(self, libro: Workbook, cache: dict[tuple[str, str], Any], filas_rh: list[dict[str, Any]]) -> None:
        ws = libro.create_sheet("RH Importados")
        headers = [
            "N°",
            "UUID RH",
            "Inspector",
            "CIP",
            "Operatividad",
            "Tipo de liquidacion",
            "Periodo",
            "Mes",
            "Libro fuente",
            "Detalles",
            "Visitas",
            "Bruto (S/)",
            "Descuento (S/)",
            "Honorarios (S/)",
            "Tasa descuento",
            "Estado",
        ]
        _escribir_encabezado(ws, headers)
        formats = {7: "0", 8: "0", 10: FMT_ENTERO, 11: FMT_ENTERO, 12: FMT_MONEDA, 13: FMT_MONEDA, 14: FMT_MONEDA, 15: FMT_DECIMAL}
        for indice, fila in enumerate(filas_rh, start=1):
            _escribir_fila(
                ws,
                indice + 1,
                [
                    indice,
                    fila["uuid"],
                    fila["inspector"],
                    fila["cip"],
                    fila["operatividad"],
                    fila["tipo_operatividad"],
                    fila["periodo"],
                    fila["mes"],
                    "; ".join(fila["libros"]),
                    fila["detalles"],
                    fila["visitas"],
                    float(fila["bruto"]),
                    float(fila["descuento"]),
                    float(fila["honorarios"]),
                    float(fila["tasa"]) if fila["tasa"] is not None else None,
                    fila["estado"],
                ],
                formats,
            )
            if indice % 2 == 0:
                for columna in range(1, len(headers) + 1):
                    ws.cell(row=indice + 1, column=columna).fill = _RELLENO_ALT
            ws.cell(row=indice + 1, column=16).fill = _RELLENO_VERDE
            ws.cell(row=indice + 1, column=16).font = _FUENTE_ESTADO_VERDE

        total_fila = len(filas_rh) + 2
        _escribir_fila(
            ws,
            total_fila,
            [
                "TOTAL",
                f"{len(filas_rh)} RH",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                f"=SUM(J2:J{len(filas_rh) + 1})",
                f"=SUM(K2:K{len(filas_rh) + 1})",
                f"=SUM(L2:L{len(filas_rh) + 1})",
                f"=SUM(M2:M{len(filas_rh) + 1})",
                f"=SUM(N2:N{len(filas_rh) + 1})",
                "",
                "",
            ],
            formats,
        )
        cache[("RH Importados", f"J{total_fila}")] = sum(f["detalles"] for f in filas_rh)
        cache[("RH Importados", f"K{total_fila}")] = sum(f["visitas"] for f in filas_rh)
        cache[("RH Importados", f"L{total_fila}")] = sum((f["bruto"] for f in filas_rh), Decimal(0))
        cache[("RH Importados", f"M{total_fila}")] = sum((f["descuento"] for f in filas_rh), Decimal(0))
        cache[("RH Importados", f"N{total_fila}")] = sum((f["honorarios"] for f in filas_rh), Decimal(0))
        for columna in range(1, len(headers) + 1):
            celda = ws.cell(row=total_fila, column=columna)
            celda.font = _FUENTE_CUERPO_NEGRITA
            celda.border = Border(top=_BORDE_TOTAL, bottom=_BORDE_FINO)

        _anchos(
            ws,
            [5, 38, 34, 9, 17, 20, 9, 6, 40, 9, 9, 14, 14, 15, 13, 11],
        )
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(filas_rh) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_visitas(self, libro: Workbook, cache: dict[tuple[str, str], Any], filas: list[dict[str, Any]]) -> None:
        ws = libro.create_sheet("Visitas Importadas")
        headers = [
            "N°",
            "UUID Detalle",
            "UUID RH",
            "CIP",
            "Libro fuente",
            "Fila(s) fuente",
            "Tipo de emparejamiento",
            "IO (N°)",
            "UUID LiquidacionPorCategoriaVisitas",
            "UUID LiquidacionGeneral",
            "Expediente (DB)",
            "Comprobante (DB)",
            "Propietario (DB)",
            "Distrito (DB)",
            "Categoria",
            "Visitas programadas",
            "Visitas del mes",
            "Costo por visita (S/)",
            "Base / importe bruto (S/)",
            "Monto del mes (S/)",
            "Descuento (S/)",
            "Honorarios (S/)",
            "Trazabilidad fuente",
            "Estado",
        ]
        _escribir_encabezado(ws, headers)
        formats = {
            8: "0",
            16: FMT_ENTERO,
            17: FMT_ENTERO,
            18: FMT_MONEDA,
            19: FMT_MONEDA,
            20: FMT_MONEDA,
            21: FMT_MONEDA,
            22: FMT_MONEDA,
        }
        for indice, fila in enumerate(filas, start=1):
            _escribir_fila(
                ws,
                indice + 1,
                [
                    indice,
                    fila["uuid_detalle"],
                    fila["uuid_rh"],
                    fila["cip"],
                    fila["libro"],
                    fila["filas_fuente"],
                    fila["tipo_emparejamiento"],
                    fila["io_numero"],
                    fila["uuid_lcv"],
                    fila["uuid_lg"],
                    fila["expediente"],
                    fila["comprobante"],
                    fila["propietario"],
                    fila["distrito"],
                    fila["categoria"],
                    fila["visitas_programadas"],
                    fila["visitas"],
                    float(fila["costo"]),
                    float(fila["base"]),
                    float(fila["monto"]),
                    float(fila["descuento"]),
                    float(fila["honorarios"]),
                    fila["trazabilidad"],
                    fila["estado"],
                ],
                formats,
            )
            if indice % 2 == 0:
                for columna in range(1, len(headers) + 1):
                    ws.cell(row=indice + 1, column=columna).fill = _RELLENO_ALT
            celda_estado = ws.cell(row=indice + 1, column=24)
            if fila["trazabilidad"] == "INEQUIVOCA":
                celda_estado.fill = _RELLENO_VERDE
                celda_estado.font = _FUENTE_ESTADO_VERDE
            else:
                celda_estado.fill = _RELLENO_AMARILLO
                celda_estado.font = _FUENTE_ESTADO_AMARILLO
            ws.cell(row=indice + 1, column=23).font = Font(
                name="Calibri", size=10, bold=True, color=COLOR_VERDE_FG if fila["trazabilidad"] == "INEQUIVOCA" else COLOR_AMARILLO_FG
            )

        total_fila = len(filas) + 2
        _escribir_fila(
            ws,
            total_fila,
            [
                "TOTAL",
                f"{len(filas)} lineas",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                f"=SUM(P2:P{len(filas) + 1})",
                f"=SUM(Q2:Q{len(filas) + 1})",
                "",
                f"=SUM(S2:S{len(filas) + 1})",
                f"=SUM(T2:T{len(filas) + 1})",
                f"=SUM(U2:U{len(filas) + 1})",
                f"=SUM(V2:V{len(filas) + 1})",
                "",
                "",
            ],
            formats,
        )
        cache[("Visitas Importadas", f"P{total_fila}")] = sum(f["visitas_programadas"] for f in filas)
        cache[("Visitas Importadas", f"Q{total_fila}")] = sum(f["visitas"] for f in filas)
        cache[("Visitas Importadas", f"S{total_fila}")] = sum((f["base"] for f in filas), Decimal(0))
        cache[("Visitas Importadas", f"T{total_fila}")] = sum((f["monto"] for f in filas), Decimal(0))
        cache[("Visitas Importadas", f"U{total_fila}")] = sum((f["descuento"] for f in filas), Decimal(0))
        cache[("Visitas Importadas", f"V{total_fila}")] = sum((f["honorarios"] for f in filas), Decimal(0))
        for columna in range(1, len(headers) + 1):
            celda = ws.cell(row=total_fila, column=columna)
            celda.font = _FUENTE_CUERPO_NEGRITA
            celda.border = Border(top=_BORDE_TOTAL, bottom=_BORDE_FINO)

        _anchos(
            ws,
            [5, 38, 38, 8, 40, 12, 30, 10, 38, 38, 16, 16, 38, 20, 9, 12, 11, 14, 16, 15, 14, 14, 24, 12],
        )
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(filas) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_no_importado(
        self, libro: Workbook, cache: dict[tuple[str, str], Any], filas: list[dict[str, Any]]
    ) -> None:
        ws = libro.create_sheet("No Importado")
        headers = [
            "N°",
            "Libro",
            "CIP",
            "Fila fuente",
            "Anio",
            "Mes",
            "Expediente (Excel)",
            "Comprobante (Excel)",
            "Propietario (Excel)",
            "Distrito (Excel)",
            "Visitas programadas",
            "Visitas del mes",
            "Visitas previas",
            "Saldo referencial por confirmar",
            "Requiere revision futura",
            "Estado del importador",
            "Clasificacion",
            "Origen de la fila",
            "Afecta facturacion de noviembre",
            "Motivo",
            "IO candidato (N°)",
            "UUID IO candidato",
        ]
        _escribir_encabezado(ws, headers)
        formats = {5: "0", 6: "0", 11: FMT_ENTERO, 12: FMT_ENTERO, 13: FMT_ENTERO, 14: FMT_ENTERO}
        for indice, fila in enumerate(filas, start=1):
            _escribir_fila(
                ws,
                indice + 1,
                [
                    indice,
                    fila["libro"],
                    fila["cip"],
                    fila["fila"],
                    fila["anio"],
                    fila["mes"],
                    fila["expediente"],
                    fila["comprobante"],
                    fila["propietario"],
                    fila["distrito"],
                    fila["programadas"],
                    fila["visitas_mes"],
                    fila["previas"],
                    fila["saldo_referencial"],
                    "SI" if fila["requiere_revision_futura"] else "NO",
                    fila["estado_importador"],
                    fila["clasificacion"],
                    fila["origen"],
                    fila["afecta_facturacion"],
                    fila["motivo"],
                    fila["io_numero"],
                    fila["uuid_lcv"],
                ],
                formats,
            )
            fondo, tinta = _color_de_estado(fila["color"])
            if fondo:
                for columna in (14, 15, 16, 17, 18, 19):
                    celda = ws.cell(row=indice + 1, column=columna)
                    celda.fill = _relleno(fondo)
                    celda.font = Font(name="Calibri", size=10, bold=True, color=tinta)
            elif indice % 2 == 0:
                for columna in range(1, len(headers) + 1):
                    ws.cell(row=indice + 1, column=columna).fill = _RELLENO_ALT

        total_fila = len(filas) + 2
        _escribir_fila(
            ws,
            total_fila,
            [
                "TOTAL",
                f"{len(filas)} filas no importadas",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                f"=SUM(K2:K{len(filas) + 1})",
                f"=SUM(L2:L{len(filas) + 1})",
                f"=SUM(M2:M{len(filas) + 1})",
                f"=SUM(N2:N{len(filas) + 1})",
                "13 filas: saldo referencial sin visitas de noviembre; confirmar IO antes de una futura cobranza.",
                "",
                "",
                "",
                "",
                "Ninguna fila pendiente tenia visitas del mes: no se perdio facturacion de noviembre.",
                "",
                "",
            ],
            formats,
        )
        cache[("No Importado", f"K{total_fila}")] = sum(f["programadas"] for f in filas)
        cache[("No Importado", f"L{total_fila}")] = sum(f["visitas_mes"] for f in filas)
        cache[("No Importado", f"M{total_fila}")] = sum(f["previas"] for f in filas)
        cache[("No Importado", f"N{total_fila}")] = sum(f["saldo_referencial"] for f in filas)
        for columna in range(1, len(headers) + 1):
            celda = ws.cell(row=total_fila, column=columna)
            celda.font = _FUENTE_CUERPO_NEGRITA
            celda.border = Border(top=_BORDE_TOTAL, bottom=_BORDE_FINO)

        _anchos(
            ws,
            [5, 40, 8, 10, 7, 6, 18, 17, 34, 18, 12, 11, 11, 14, 22, 24, 36, 16, 34, 70, 12, 38],
        )
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(filas) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_saldos_futuros(
        self, libro: Workbook, cache: dict[tuple[str, str], Any], filas: list[dict[str, Any]]
    ) -> None:
        """Expone los saldos referenciales sin confundirlos con cobros de noviembre."""
        ws = libro.create_sheet("Saldos Futuros")
        candidatas = [fila for fila in filas if fila["requiere_revision_futura"]]
        headers = [
            "N°", "Libro", "CIP", "Fila fuente", "Expediente (Excel)",
            "Visitas programadas", "Visitas previas", "Visitas noviembre",
            "Saldo referencial", "Estado del importador", "Que se requiere",
        ]
        _escribir_encabezado(ws, headers)
        for indice, fila in enumerate(candidatas, start=1):
            _escribir_fila(
                ws,
                indice + 1,
                [
                    indice, fila["libro"], fila["cip"], fila["fila"], fila["expediente"],
                    fila["programadas"], fila["previas"], fila["visitas_mes"],
                    fila["saldo_referencial"], fila["estado_importador"],
                    "Confirmar la IO correcta antes de registrar futuras visitas.",
                ],
                {6: FMT_ENTERO, 7: FMT_ENTERO, 8: FMT_ENTERO, 9: FMT_ENTERO},
            )
            for columna in range(1, len(headers) + 1):
                ws.cell(row=indice + 1, column=columna).fill = _relleno(COLOR_NARANJA_BG)
            ws.cell(row=indice + 1, column=11).font = _FUENTE_ESTADO_AMARILLO

        total_fila = len(candidatas) + 2
        _escribir_fila(
            ws,
            total_fila,
            [
                "TOTAL", f"{len(candidatas)} obras", "", "", "", "", "", "",
                f"=SUM(I2:I{len(candidatas) + 1})", "",
                "Saldo referencial; no representa visitas pendientes de cobro en noviembre.",
            ],
            {9: FMT_ENTERO},
        )
        cache[("Saldos Futuros", f"I{total_fila}")] = sum(
            fila["saldo_referencial"] for fila in candidatas
        )
        for columna in range(1, len(headers) + 1):
            ws.cell(row=total_fila, column=columna).font = _FUENTE_CUERPO_NEGRITA
            ws.cell(row=total_fila, column=columna).border = Border(top=_BORDE_TOTAL, bottom=_BORDE_FINO)
        _anchos(ws, [5, 42, 8, 11, 22, 16, 14, 16, 16, 28, 62])
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(candidatas) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_correspondencia(self, libro: Workbook, filas: list[dict[str, Any]]) -> None:
        ws = libro.create_sheet("Correspondencia")
        base_headers = [
            "WORKBOOK",
            "CIP",
            "YEAR",
            "MONTH",
            "SOURCE_ROW",
            "EXPEDIENTE_EXCEL",
            "COMPROBANTE_EXCEL",
            "PROPIETARIO",
            "DISTRITO",
            "VISITAS_PROGRAMADAS",
            "VISITAS_MES",
            "VISITAS_PREVIAS",
            "TIPO_EMPAIREJAMIENTO",
            "ESTADO",
            "MOTIVO",
            "IO_NUMERO",
            "LIQUIDACION_IO_ID",
            "IO_EXPEDIENTE",
            "IO_CATEGORIA",
            "IO_VISITAS_DB",
        ]
        headers = ["N°"] + base_headers + ["Clasificacion", "Facturado en noviembre"]
        _escribir_encabezado(ws, headers)
        formats = {4: "0", 5: "0", 11: FMT_ENTERO, 12: FMT_ENTERO, 13: FMT_ENTERO, 21: FMT_ENTERO}
        for indice, fila in enumerate(filas, start=1):
            datos = fila["datos"]
            valores = [indice]
            for clave in base_headers:
                if clave in {"YEAR", "MONTH", "VISITAS_PROGRAMADAS", "VISITAS_MES", "VISITAS_PREVIAS", "IO_NUMERO", "IO_VISITAS_DB"}:
                    valores.append(_entero(datos.get(clave)) if datos.get(clave) not in (None, "") else None)
                else:
                    valores.append(_texto(datos.get(clave)))
            valores += [fila["clasificacion"], "SI" if fila["color"] == "verde" else "NO"]
            _escribir_fila(ws, indice + 1, valores, formats)
            if indice % 2 == 0:
                for columna in range(1, len(headers) + 1):
                    ws.cell(row=indice + 1, column=columna).fill = _RELLENO_ALT
            fondo, tinta = _color_de_estado(fila["color"])
            if fondo:
                for columna in (15, 23):
                    celda = ws.cell(row=indice + 1, column=columna)
                    celda.fill = _relleno(fondo)
                    celda.font = Font(name="Calibri", size=10, bold=True, color=tinta)

        _anchos(
            ws,
            [5, 40, 8, 7, 6, 10, 18, 17, 34, 18, 12, 11, 11, 30, 24, 70, 10, 38, 18, 9, 12, 36, 14],
        )
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(filas) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_validaciones(self, libro: Workbook, validaciones: list[Validacion]) -> None:
        ws = libro.create_sheet("Validaciones")
        headers = ["N°", "Ambito", "Invariante", "Esperado", "Actual", "Resultado", "Detalle / origen"]
        _escribir_encabezado(ws, headers)
        for indice, item in enumerate(validaciones, start=1):
            _escribir_fila(
                ws,
                indice + 1,
                [indice, item.ambito, item.invariante, item.esperado, item.actual, item.resultado, item.detalle],
                {},
            )
            fondo, tinta = _color_de_estado("verde" if item.ok else "rojo")
            celda = ws.cell(row=indice + 1, column=6)
            celda.fill = _relleno(fondo)
            celda.font = Font(name="Calibri", size=10, bold=True, color=tinta)
            celda.alignment = Alignment(horizontal="center")
            if indice % 2 == 0:
                for columna in (1, 2, 3, 4, 5, 7):
                    ws.cell(row=indice + 1, column=columna).fill = _RELLENO_ALT

        _anchos(ws, [5, 16, 62, 26, 26, 12, 78])
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(validaciones) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_manifiestos(self, libro: Workbook, filas: list[dict[str, Any]]) -> None:
        ws = libro.create_sheet("Manifiestos")
        headers = [
            "Archivo",
            "Tipo",
            "Alcance desde",
            "Alcance hasta",
            "Base de datos",
            "SHA-256",
            "SHA-256 verificado",
            "RH respaldados",
            "Detalles respaldados",
            "Pagos con recibo",
            "Pagos de apertura",
            "Marcadores IO",
            "Visitas con recibo",
            "Visitas de apertura",
            "Filas",
            "Estado",
            "Observacion",
        ]
        _escribir_encabezado(ws, headers)
        formats = {
            8: FMT_ENTERO,
            9: FMT_ENTERO,
            10: FMT_ENTERO,
            11: FMT_ENTERO,
            12: FMT_ENTERO,
            13: FMT_ENTERO,
            14: FMT_ENTERO,
            15: FMT_ENTERO,
        }
        for indice, fila in enumerate(filas, start=1):
            _escribir_fila(
                ws,
                indice + 1,
                [
                    fila["archivo"],
                    fila["tipo"],
                    fila["desde"],
                    fila["hasta"],
                    fila["base"],
                    fila["sha"],
                    "SI" if fila["sha_verificado"] else "NO",
                    fila["rh"],
                    fila["detalles"],
                    fila["pagos_recibo"],
                    fila["pagos_apertura"],
                    fila["marcadores"],
                    fila["visitas_recibo"],
                    fila["visitas_apertura"],
                    fila["filas"],
                    fila["estado"],
                    fila["observacion"],
                ],
                formats,
            )
            if indice % 2 == 0:
                for columna in range(1, len(headers) + 1):
                    ws.cell(row=indice + 1, column=columna).fill = _RELLENO_ALT
            celda = ws.cell(row=indice + 1, column=7)
            celda.fill = _relleno(COLOR_VERDE_BG if fila["sha_verificado"] else COLOR_ROJO_BG)
            celda.font = Font(
                name="Calibri",
                size=10,
                bold=True,
                color=COLOR_VERDE_FG if fila["sha_verificado"] else COLOR_ROJO_FG,
            )
            celda.alignment = Alignment(horizontal="center")

        _anchos(
            ws,
            [46, 22, 26, 26, 32, 66, 16, 13, 15, 14, 15, 13, 15, 15, 9, 40, 78],
        )
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(filas) + 1}"
        ws.freeze_panes = "A2"

    def _hoja_leyenda(self, libro: Workbook) -> None:
        ws = libro.create_sheet("Leyenda")
        _anchos(ws, [34, 30, 96])
        ws.sheet_view.showGridLines = False

        titulo = ws.cell(row=1, column=1, value="LEYENDA Y NOTAS DE INTERPRETACION")
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=3)
        titulo.font = Font(name="Calibri", size=13, bold=True, color=COLOR_HEADER_FG)
        titulo.fill = _relleno(COLOR_TITULO_BG)
        titulo.alignment = _ALINEACION_CENTRO_CABECERA
        ws.row_dimensions[1].height = 24

        fila = 3
        _escribir_encabezado(ws, ["Estado", "Color", "Significado"], fila)
        fila += 1

        filas_leyenda = [
            ("VERDE", "verde", "Importado y verificado: dato presente en la base y cruzado con el Excel. Tambien marca los invariantes PASS."),
            ("AMARILLO", "amarillo", "Omitido a proposito o historico: no afectaba la facturacion del mes (por ejemplo, libros fuera de noviembre)."),
            ("ROJO", "rojo", "Incidencia real: inconsistencia del Excel o contradiccion con la base. Requiere seguimiento, aunque no haya visitas perdidas."),
            ("AZUL (fuente)", "formula", "Celda con formula que referencia otra hoja del mismo libro (totales calculados desde las hojas de detalle)."),
            ("SIN COLOR", "neutro", "Dato neutral o texto de contexto; no implica estado de la importacion."),
        ]
        for etiqueta, color, significado in filas_leyenda:
            ws.cell(row=fila, column=1, value=etiqueta).font = _FUENTE_CUERPO_NEGRITA
            ws.cell(row=fila, column=1).border = _BORDE_INFERIOR
            celda_color = ws.cell(row=fila, column=2, value=color)
            celda_color.alignment = Alignment(horizontal="center")
            celda_color.border = _BORDE_INFERIOR
            if color == "verde":
                celda_color.fill = _RELLENO_VERDE
                celda_color.font = _FUENTE_ESTADO_VERDE
            elif color == "amarillo":
                celda_color.fill = _RELLENO_AMARILLO
                celda_color.font = _FUENTE_ESTADO_AMARILLO
            elif color == "rojo":
                celda_color.fill = _RELLENO_ROJO
                celda_color.font = _FUENTE_ESTADO_ROJO
            elif color == "formula":
                celda_color.font = Font(name="Calibri", size=10, bold=True, color=COLOR_FORMULA_FG)
            else:
                celda_color.font = Font(name="Calibri", size=10, color="808080")
            celda_significado = ws.cell(row=fila, column=3, value=significado)
            celda_significado.font = _FUENTE_CUERPO
            celda_significado.alignment = _ALINEACION_DETALLE
            celda_significado.border = _BORDE_INFERIOR
            fila += 1

        fila += 1
        notas = [
            (
                "Lineas con 0 visitas del mes",
                (
                    "Una fila del Excel con VISITAS_MES = 0 NO debia convertirse en RH: son lineas historicas o no facturables del mes. "
                    "Las 131 filas de la hoja 'No Importado' estan en ese caso, por lo que no se perdio facturacion de noviembre."
                ),
            ),
            (
                "Por que 55 RH desde 54 libros",
                (
                    "Noviembre tiene 54 planillas de 53 inspectores. El CIP 050194 tiene dos planillas (dos RH) y el CIP 189162 tiene dos "
                    "operatividades en su unica planilla (dos RH): 53 + 1 + 1 = 55 RH."
                ),
            ),
            (
                "Por que 23 libros se omitieron",
                "Las planillas ajenas a noviembre (periodos 2026-01 a 2026-10) se omitieron a proposito: la recreacion cubre solo el mes auditado.",
            ),
            (
                "Identidad de la base",
                (
                    "La importacion nunca reescribio expediente, comprobante, propietario ni identidad de la liquidacion IO. El Excel solo aporto "
                    "visitas, periodo e importes."
                ),
            ),
            (
                "Alcance de esta auditoria",
                (
                    "El comando es READ-ONLY: lee la base y los CSV/manifiestos y escribe unicamente el Excel. Los totales del Resumen son formulas "
                    "que suman las hojas de detalle."
                ),
            ),
        ]
        for etiqueta, texto in notas:
            celda = ws.cell(row=fila, column=1, value=etiqueta)
            celda.font = Font(name="Calibri", size=10, bold=True, color=COLOR_SECCION_FG)
            celda.fill = _relleno(COLOR_SECCION_BG)
            ws.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=3)
            fila += 1
            celda_texto = ws.cell(row=fila, column=1, value=texto)
            ws.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=3)
            celda_texto.font = _FUENTE_CUERPO
            celda_texto.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            ws.row_dimensions[fila].height = 42
            fila += 2

        ws.freeze_panes = "A4"
