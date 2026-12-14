"""Safely import monthly inspector RH data from the historical Excel workbooks."""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal
from datetime import date, datetime, timezone as datetime_timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from openpyxl import load_workbook

from modules.finanzas.domain.models.detalle_honorario_inspector import (
    DetalleHonorarioInspector,
)
from modules.finanzas.domain.models.registro_pago_inspector import RegistroPagoInspector
from modules.finanzas.domain.models.recibo_honorario_inspector_mensual import (
    ReciboHonorarioInspectorMensual,
)
from modules.finanzas.domain.schemas import RHInspectorCotizarIn
from modules.finanzas.domain.services.finanzas_core_service import FinanzasCoreService
from modules.finanzas.domain.services.flujos.rh_inspector_mensual_flujo import (
    RHInspectorMensualCrearFlujo,
    RHInspectorMensualCotizarFlujo,
)
from modules.liquidaciones.models import LiquidacionComprobante
from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.liquidacion_tipo import (
    LiquidacionContinuidadVisitas,
    LiquidacionPorCategoriaVisitas,
)
from modules.liquidaciones.domain.models.inspector import (
    Inspector,
    LiquidacionInspector,
)
from modules.usuarios.domain.models.perfil_ingeniero import (
    EspecialidadRevision,
    EspecialidadRevisionCapitulo,
)
from modules.usuarios.domain.services.core.perfil_ingeniero_core_service import (
    PerfilIngenieroCoreService,
)


# Fuente por defecto: las planillas de NOVIEMBRE 2026 (``rh_io_2``, 77 Excel).
# La carpeta ``rh_io`` es la ronda anterior (octubre 2026, 75 Excel) y se conserva
# como respaldo histórico; para usarla hay que pasar ``--source`` a mano.
DEFAULT_SOURCE = (
    Path(__file__).resolve().parents[4]
    / "core_application"
    / "seeds"
    / "historico"
    / "rh_io_2"
)
MONTHS = {
    "ENERO": 1, "FEBRERO": 2, "MARZO": 3, "ABRIL": 4, "MAYO": 5, "JUNIO": 6,
    "JULIO": 7, "AGOSTO": 8, "SETIEMBRE": 9, "SEPTIEMBRE": 9, "OCTUBRE": 10,
    "NOVIEMBRE": 11, "DICIEMBRE": 12,
}

# These three source rows are known legacy discrepancies.  The source signature
# identifies the row; the target identity is always resolved from the database.
MANUAL_OVERRIDES = (
    {
        "workbook": "Liquidacion Ing Mauricio Quiquia Orbal 2026.xlsx",
        "reported_row": 10,
        "cip": "081225",
        "excel_expediente": "26593-2026",
        "excel_comprobante_token": "B02-00130049",
        "programadas": 9,
        "visitas_mes": 2,
        "costo_por_visita": Decimal("484.00"),
        "importe_bruto": Decimal("4356.00"),
        "target_liquidacion_general_id": "a190acf7-a374-4a22-a16f-5074f61fa5c3",
        "target_io_numero": 38,
        "target_expediente": "26593-2026",
        "target_comprobante": "B02-00130049",
        "target_owner": "PALACIOS CHIRINOS AMANDA AURORA",
        "target_categoria": "4",
        "continuidad_monto_acumulado": Decimal("4356.00"),
        "continuidad_subtotal_credito": Decimal("1831.50"),
        "target_subtotal": Decimal("2524.50"),
    },
    {
        "workbook": "Liquidacion Ing Mejia Azañero Jessica 2026.xlsx",
        "reported_row": 11,
        "cip": "063986",
        "excel_expediente": "47330-2024",
        "excel_comprobante_token": "F04-00051501",
        "programadas": 3,
        "visitas_mes": 1,
        "costo_por_visita": Decimal("484.00"),
        "importe_bruto": Decimal("1452.00"),
        "target_io_numero": 10509,
        "target_expediente": "47324-2024",
        "target_comprobante": "F04-00051501",
        "target_owner": "CHINA CIVIL ENGINEERING CONSTRUCTION CORPORATION SUCURSAL DEL PERU",
        "target_categoria": "4",
    },
    {
        "workbook": "Liquidacion Ing Sulca Andres 2026.xlsx",
        "reported_row": 12,
        "cip": "096404",
        "excel_expediente": "26865-2025",
        "excel_comprobante_token": "F01-00039679",
        "programadas": 2,
        "visitas_mes": 1,
        "costo_por_visita": Decimal("231.00"),
        "importe_bruto": Decimal("462.00"),
        "target_io_numero": 10749,
        "target_expediente": "26865-2025",
        "target_comprobante": "F01-00039679",
        "target_owner": "A & C CONSTRUCTORA VILLAVICENCIO E.I.R.L.",
        "target_categoria": "3",
    },
)


def _text(value) -> str:
    return str(value or "").strip()


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _decimal(value) -> Decimal | None:
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except (ArithmeticError, ValueError):
        return None


def _parse_period(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(20\d{2})-(0[1-9]|1[0-2])", _text(value))
    if not match:
        raise CommandError("--period debe tener formato YYYY-MM")
    return int(match.group(1)), int(match.group(2))


def _parse_exclusion_datetime(value: str, option: str) -> datetime:
    parsed = parse_datetime(value)
    if parsed is None:
        raise CommandError(f"{option} debe ser una fecha ISO-8601")
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, datetime_timezone.utc)
    return parsed.astimezone(datetime_timezone.utc)


def _manual_override_for_row(
    workbook: str,
    cip: str,
    expediente: str,
    comprobante: str,
    programadas: int,
    visitas_mes: int,
    costo_por_visita,
    importe_bruto,
):
    """Return the validated override for one known discrepant source row."""
    for override in MANUAL_OVERRIDES:
        if workbook != override["workbook"]:
            continue
        if _match_expediente(expediente) != _match_expediente(
            override["excel_expediente"]
        ):
            continue
        if override["excel_comprobante_token"] not in comprobante.upper():
            continue

        actual = {
            "cip": cip,
            "programadas": programadas,
            "visitas_mes": visitas_mes,
            "costo_por_visita": Decimal(str(costo_por_visita or 0)),
            "importe_bruto": Decimal(str(importe_bruto or 0)),
        }
        expected = {
            "cip": override["cip"],
            "programadas": override["programadas"],
            "visitas_mes": override["visitas_mes"],
            "costo_por_visita": override["costo_por_visita"],
            "importe_bruto": override["importe_bruto"],
        }
        differences = [
            f"{key}={actual[key]!r} (esperado {expected[key]!r})"
            for key in expected
            if actual[key] != expected[key]
        ]
        if differences:
            raise CommandError(
                f"Override manual invalido para {workbook}: " + ", ".join(differences)
            )
        return override
    return None


def _match_text(value) -> str:
    return " ".join(
        "".join(
            char for char in unicodedata.normalize("NFKD", _text(value).upper())
            if not unicodedata.combining(char)
        ).split()
    )


def _match_expediente(value) -> str:
    """Clave comparable de un numero de obra.

    El legacy escribio el mismo numero de expediente de varias formas
    (`E-00780-2024/24393` y `E-00780-2024/024393` son la misma obra). Se
    comparan quitando los ceros a la izquierda de cada segmento numerico.
    """
    text = _text(value).upper()
    if not text:
        return ""
    partes = []
    for parte in re.split(r"[^A-Z0-9]+", text):
        if not parte:
            continue
        if parte.isdigit():
            partes.append(parte.lstrip("0") or "0")
        else:
            partes.append(parte)
    return "-".join(partes)


def _norm_serie(serie: str) -> str:
    """Serie de comprobante normalizada.

    El legacy escribio la serie con ceros de mas (``B009``, ``F001``, ``B002``,
    ``F004``, ``F007``) donde la base la tiene de 2 digitos (``B09``, ``F01``,
    ``B02``, ``F04``, ``F07``).
    """
    txt = (serie or "").strip().upper()
    match = re.match(r"^([A-Z]*)(\d*)$", txt)
    if not match:
        return txt
    letras, numero = match.groups()
    if numero:
        numero = numero.lstrip("0") or "0"
        if len(numero) == 1:
            numero = numero.zfill(2)
    return f"{letras}{numero}"


def _match_comprobante(serie: str, numero: str) -> tuple[str, str]:
    """Clave comparable de un comprobante (serie, numero) sin ceros de mas.

    El legacy escribio el numero de comprobante con ceros de mas en unas
    planillas y sin ellos en otras (``B09-00006742`` vs ``B09-0006742``): es
    el mismo comprobante. El numero es la clave mas fuerte del cruce (es el
    numero de factura de la obra), asi que se compara normalizado.
    """
    return (
        _norm_serie(serie),
        ((numero or "").strip().upper().lstrip("0")) or "0",
    )


def _misma_obra_por_numero(
    numero: str,
    anio: str,
    obra_index: dict,
    excluir: set,
) -> list:
    """Liquidaciones de la MISMA obra (numero de obra) con anio compatible.

    El legacy partio una misma obra en varias liquidaciones: una con las 23
    visitas ya pagadas y otras con 1 visita cada una, todas con el mismo
    numero de obra. Si la liquidacion que le toca a una fila ya no tiene
    saldo, la visita se puede facturar en otra de esa misma obra.
    """
    candidatas = []
    for anio_candidato, lcvqs in obra_index.get(numero, {}).items():
        if anio and anio_candidato:
            if len(anio) == 2 and len(anio_candidato) == 4:
                if not anio_candidato.endswith(anio):
                    continue
            elif len(anio_candidato) == 2 and len(anio) == 4:
                if not anio.endswith(anio_candidato):
                    continue
            elif anio != anio_candidato:
                continue
        for lcv in lcvqs:
            if lcv.id not in excluir:
                candidatas.append(lcv)
    return candidatas


def _dividir_expediente(texto: str) -> tuple[str, str]:
    """Separa el numero de obra del anio: ("012107011", "2021").

    El legacy escribio el anio completo (2021) o abreviado (21), y a veces lo
    omisio. La obra se identifica con el numero + el anio: dos expedientes
    ``132338-2021`` y ``132338-2024`` son obras distintas. Cada segmento lleva
    sus ceros a la izquierda normalizados (``024393`` = ``24393``).
    """
    partes = [p for p in re.split(r"[^A-Z0-9]+", (texto or "").upper()) if p]
    if not partes:
        return "", ""
    anio = ""
    if len(partes) > 1 and partes[-1].isdigit() and len(partes[-1]) in (2, 4):
        anio = partes[-1]
        partes = partes[:-1]
    numero = "".join(p.lstrip("0") or "0" for p in partes)
    if numero.startswith("E") and len(numero) > 1 and numero[1].isdigit():
        numero = numero[1:]
    return numero, anio


def _expediente_mismo(a: str, b: str) -> bool:
    """True cuando dos textos de expediente apuntan a la misma obra.

    Tolera el anio abreviado (``21`` vs ``2021``), el anio omitido, la letra
    ``E`` de prefijo o sin ella, y la ``I`` escrita donde va un ``1``.
    """
    na, ya = _dividir_expediente(a)
    nb, yb = _dividir_expediente(b)
    if not na or not nb:
        return False
    if na != nb:
        if na.replace("I", "1") != nb.replace("I", "1"):
            return False
    if ya and yb:
        if len(ya) == 2 and len(yb) == 4:
            return yb.endswith(ya)
        if len(yb) == 2 and len(ya) == 4:
            return ya.endswith(yb)
        return ya == yb
    return True


def _expediente_compatible(a: str, b: str) -> bool:
    """True cuando los expedientes pueden ser la misma obra.

    Una fila del Excel puede traer varios expedientes separados por ``/``; en
    ese caso basta con que uno de ellos coincida.
    """
    partes_a = [p for p in re.split(r"[/;]", a or "") if p.strip()]
    partes_b = [p for p in re.split(r"[/;]", b or "") if p.strip()]
    if not partes_a or not partes_b:
        return False
    return any(_expediente_mismo(pa, pb) for pa in partes_a for pb in partes_b)


RUIDO_PROPIETARIO = {
    "SA",
    "SACL",
    "SAC",
    "SACSA",
    "SAS",
    "SRL",
    "SRLS",
    "EIRL",
    "EIEIRL",
    "SOCIEDAD",
    "ANONIMA",
    "CERRADA",
    "LIMITADA",
    "EMPRESA",
    "CO",
    "CIA",
    "Y",
    "DE",
    "LA",
    "EL",
    "LOS",
    "LAS",
    "DEL",
}


def _tokens_propietario(valor) -> set[str]:
    """Tokens con significado del nombre de un propietario (sin ruido societario)."""
    limpio = _match_text(valor)
    return {
        token
        for token in limpio.split()
        if token not in RUIDO_PROPIETARIO and len(token) > 1
    }


def _propietario_compatible(owner_excel: str, owner_base: str) -> bool:
    """True cuando el propietario del Excel y el de la base son la misma persona.

    El propietario es la identidad de la obra: si NO coincide, el comprobante
    o el expediente que coincidieron pertenecen a otra obra y la linea no se
    puede pegar ahi (el legacy reutilizo comprobantes y expedientes entre
    obras distintas).
    """
    tokens_excel = _tokens_propietario(owner_excel)
    tokens_base = _tokens_propietario(owner_base)
    if not tokens_excel or not tokens_base:
        return True
    if tokens_excel & tokens_base:
        return True
    # el legacy a veces escribia el nombre incompleto (o completo)
    return tokens_excel <= tokens_base or tokens_base <= tokens_excel


def _propietario_de(lcv) -> str:
    """Nombre del propietario del proyecto de una liquidacion IO."""
    lg = lcv.liquidacion_general
    proyecto = getattr(lg, "proyecto", None)
    return proyecto.nombre_propietario if proyecto else ""


def _misma_obra(
    expediente_a: str,
    comprobante_a: str,
    visitas_a: int,
    expediente_b: str,
    comprobante_b: str,
    visitas_b: int,
) -> bool:
    """True when two Excel rows refer to the same IO liquidación.

    El legacy repartió las visitas del mes de una misma obra en varias filas y
    reutilizó el mismo comprobante para obras distintas. Solo son la misma
    obra si coinciden el expediente (normalizado), el comprobante y el número
    de inspecciones programadas.
    """
    return (
        _match_expediente(expediente_a) == _match_expediente(expediente_b)
        and (comprobante_a or "").strip().upper() == (comprobante_b or "").strip().upper()
        and (visitas_a or 0) == (visitas_b or 0)
    )


def _saldo_por_liquidacion(
    programadas: int,
    previas_excel: int,
    visitas_mes: int,
    pagadas_sistema: int,
) -> tuple[int, int, str]:
    """Saldo disponible de una liquidación IO para las visitas del mes.

    Devuelve ``(saldo, previas_efectivas, nota)``.

    ``previas_efectivas`` es el número de visitas ya pagadas con el que se
    debe trabajar. Normalmente es el que trae el Excel. Pero si la fila del
    Excel es aritméticamente imposible (pide más visitas de las que quedan
    después de las ya pagadas), se usa el registro del sistema: en ese caso
    la columna del Excel es la que está mal y el sistema es la fuente.
    """
    saldo = (programadas or 0) - (previas_excel or 0)
    if visitas_mes <= saldo:
        return saldo, previas_excel, ""
    if (programadas or 0) < (previas_excel or 0) + (visitas_mes or 0):
        saldo_sistema = (programadas or 0) - (pagadas_sistema or 0)
        if visitas_mes <= saldo_sistema:
            return (
                saldo_sistema,
                pagadas_sistema,
                f"La columna 'pagadas hasta mes anterior' del Excel ({previas_excel}) "
                f"es imposible: la liquidacion tiene {programadas} visitas programadas "
                f"y el Excel pide {visitas_mes} mas. Se cobro contra el registro del "
                f"sistema ({pagadas_sistema} visitas pagadas).",
            )
    return saldo, previas_excel, ""


def _composite_key(owner: str, district: str, assigned_visits: int) -> tuple[str, str, int]:
    return _match_text(owner), _match_text(district), assigned_visits


def _composite_matches(composite_index: dict, owner: str, district: str, assigned_visits: int, used_lcv_ids: set):
    """Find unused IO rows by the historical owner, district and assigned visits key."""
    if not owner or not district or not assigned_visits:
        return []
    return [
        lcv for lcv in composite_index.get(_composite_key(owner, district, assigned_visits), [])
        if lcv.id not in used_lcv_ids
    ][:2]


def _headers(ws):
    for row in ws.iter_rows():
        values = [_text(cell.value).upper() for cell in row]
        if any(value.startswith("EXPEDIENTE") for value in values) and any(
            "INSP" in value and "MES" in value for value in values
        ):
            return row[0].row, values
    return None, []


def _period(ws, values_ws) -> tuple[int, int] | None:
    for row in ws.iter_rows():
        for cell in row:
            if isinstance(cell.value, str) and "HLOOKUP(" in cell.value.upper():
                value = _text(values_ws[cell.coordinate].value).upper()
                for name, number in MONTHS.items():
                    match = re.search(rf"{name}\s*(20\d{{2}})", value)
                    if match:
                        return int(match.group(1)), number
    return None


def _especialidad_por_capitulo(capitulo_id):
    """Specialty of review resolved from the inspector's professional chapter.

    Falls back to the generic inspection specialty when the chapter has no
    mapping, so the migration is not blocked; the case is reported instead.
    """
    if not capitulo_id:
        return None, "SIN_CAPITULO"
    mapeos = list(
        EspecialidadRevisionCapitulo.objects.filter(capitulo_id=capitulo_id)
        .select_related("especialidad_revision")[:2]
    )
    if len(mapeos) == 1:
        return mapeos[0].especialidad_revision, None
    if len(mapeos) > 1:
        return None, "CAPITULO_AMBIGUO"
    generica = EspecialidadRevision.objects.filter(
        nombre__iexact="Inspección de Obra"
    ).first()
    if generica is None:
        generica = EspecialidadRevision.objects.order_by("nombre").first()
    if generica is None:
        return None, "SIN_ESPECIALIDAD_REVISION"
    return generica, "CAPITULO_SIN_MAPEO"


def _ensure_inspector_io(cip: str, lcv, apply: bool, cache: dict | None = None):
    """Hydrate the collegiate profile and link an unassigned IO to the inspector.

    An IO that already has an inspector keeps that assignment, even when its
    historical RH belongs to another inspector. New links are created WITHOUT
    operativity (``inspector_operacion`` stays null, legacy style). No
    operativity is created nor modified.

    ``cache`` memoizes the CIP resolution for the whole run: the CIP endpoint
    is consulted once per inspector, not once per row.
    """
    inspector = None
    especialidad = None
    status = ""
    if cache is not None and cip in cache:
        inspector, especialidad, status = cache[cip]
        if inspector is None:
            return None, status
    else:
        perfil, status = PerfilIngenieroCoreService().hydrate_perfil_from_cip(
            cip,
            dry_run=not apply,
            refresh_if_incomplete=True,
        )
        if perfil is None:
            if cache is not None:
                cache[cip] = (None, None, status)
            return None, status
        inspector, _ = Inspector.objects.get_or_create(perfil_ingeniero=perfil)
        especialidad, especialidad_status = _especialidad_por_capitulo(perfil.capitulo_id)
        status = especialidad_status or status
        if cache is not None:
            cache[cip] = (inspector, especialidad, status)
    if LiquidacionInspector.objects.filter(liquidacion=lcv).exists():
        return inspector, status or "EXISTING_IO_INSPECTOR_PRESERVED"
    if especialidad is None:
        return None, status
    LiquidacionInspector.objects.get_or_create(
        liquidacion=lcv,
        inspector=inspector,
        defaults={
            "inspector_operacion": None,
            "especialidad_revision": especialidad,
        },
    )
    return inspector, status


def _ensure_billed_inspector_ios(
    cip: str,
    rows: list[tuple],
    cache: dict | None = None,
):
    """Prepare only IOs with visits billed in this RH import batch."""
    inspector = None
    status = "NO_MONTHLY_VISITS"
    billed_lcvs = {
        lcv.id: lcv
        for _, lcv, _, visitas_mes in rows
        if visitas_mes
    }
    for lcv in billed_lcvs.values():
        inspector, status = _ensure_inspector_io(
            cip,
            lcv,
            apply=True,
            cache=cache,
        )
        if inspector is None:
            return None, status
    return inspector, status


def _visitas_ya_facturadas(
    cip: str,
    periodo: int,
    mes: int,
    excluded_receipt_ids: set | None = None,
) -> dict[str, int]:
    """Visitas ya facturadas por liquidacion IO en un recibo de ese inspector.

    Clave: id de la liquidacion. Valor: visitas liquidadas.
    """
    inspector = Inspector.objects.filter(perfil_ingeniero__cip=cip).first()
    if inspector is None:
        return {}
    details = DetalleHonorarioInspector.objects.filter(
        recibo_mensual__inspector=inspector,
        recibo_mensual__periodo=periodo,
        recibo_mensual__mes=mes,
    )
    if excluded_receipt_ids:
        details = details.exclude(recibo_mensual_id__in=excluded_receipt_ids)
    return {
        str(lcv_id): visitas or 0
        for lcv_id, visitas in details.values_list(
            "liquidacion_por_categoria_visitas_id", "inspecciones_liquidadas"
        )
    }


def _rh_ya_importado(cip: str, periodo: int, mes: int) -> bool:
    """True when a monthly receipt already exists for that inspector and period."""
    inspector = Inspector.objects.filter(perfil_ingeniero__cip=cip).first()
    if inspector is None:
        return False
    return ReciboHonorarioInspectorMensual.objects.filter(
        inspector=inspector, periodo=periodo, mes=mes
    ).exists()


def _should_shift_to_alternate_liquidacion(
    saldo_candidato: int,
    visitas_mes: int,
    facturadas_mismo_periodo: int,
) -> bool:
    """Use another IO only when the current one was exhausted before this RH."""
    return (
        visitas_mes > 0
        and saldo_candidato <= 0
        and facturadas_mismo_periodo < visitas_mes
    )


def _diagnostico_sin_match(expediente: str, owner: str, district: str, visitas: int, index: dict) -> str:
    """High-level reason why an Excel row could not be linked to an IO row.

    The reason is expressed in business terms so it can be reviewed without
    reading the code: the row is not silently dropped, it is explained.
    """
    if expediente.upper() == "DATO":
        return "Fila de relleno del Excel: no contiene datos de una liquidacion real."
    expedientes = index["expedientes"]
    por_propietario = index["por_propietario"]
    por_propietario_distrito = index["por_propietario_distrito"]
    clave_expediente = _match_text(expediente)
    clave_propietario = _match_text(owner)
    clave_distrito = _match_text(district)
    if clave_expediente in expedientes:
        return (
            "El expediente SI existe en la base, pero con otros datos: el propietario, "
            "el distrito o las inspecciones programadas del Excel no coinciden con los registrados."
        )
    if (clave_propietario, clave_distrito) in por_propietario_distrito:
        return (
            "El propietario y el distrito existen en la base, pero con otro numero "
            "de inspecciones programadas (clave con visitas no coincide)."
        )
    if clave_propietario in por_propietario:
        return (
            "El propietario existe en la base, pero en otro distrito: la clave "
            "propietario + distrito no coincide con ninguna liquidacion IO."
        )
    return (
        "No existe en la base: ni el expediente ni el propietario + distrito "
        "aparecen en ninguna liquidacion IO."
    )


def _candidato_coincide(lcv, owner: str, district: str, visitas: int, importe_bruto) -> bool:
    """True when the candidate liquidación matches the Excel row on all data."""
    lg = lcv.liquidacion_general
    proyecto = getattr(lg, "proyecto", None)
    if proyecto is not None:
        owner_db = _match_text(proyecto.nombre_propietario)
        owner_excel = _match_text(owner)
        if owner_db != owner_excel:
            tokens_db = set(owner_db.split())
            tokens_excel = set(owner_excel.split())
            if not (tokens_db & tokens_excel):
                return False
        distrito_db = _match_text(
            proyecto.distrito.nombre if proyecto.distrito else ""
        )
        if _match_text(district) not in distrito_db and distrito_db not in _match_text(district):
            return False
    if (lcv.cantidad_visitas or 0) != (visitas or 0):
        return False
    if importe_bruto is not None and lg.sub_total is not None:
        if abs(Decimal(lg.sub_total) - Decimal(importe_bruto)) > Decimal("1"):
            return False
    return True


def _numero_liquidacion(lcv) -> str:
    """N° de la liquidacion IO (columna 'N° LIQ.' del sistema).

    En las liquidaciones importadas del legacy es el ID de la fila del CSV.
    """
    if lcv is None:
        return ""
    inspeccion = getattr(lcv.liquidacion_general, "inspeccion_obra", None)
    if inspeccion is None:
        return ""
    return str(inspeccion.numero or "")


def _resolve_manual_override(override, lcv_por_general_id, comprobante_index):
    """Resolve and validate a manual target without copying source identity."""
    general_id = override.get("target_liquidacion_general_id")
    if general_id:
        candidatos = [lcv_por_general_id.get(general_id)]
        candidatos = [candidate for candidate in candidatos if candidate is not None]
    else:
        serie, numero = override["target_comprobante"].split("-", 1)
        candidatos = [
            lcv
            for _expediente, lcv in comprobante_index.get(
                _match_comprobante(serie, numero), []
            )
            if _numero_liquidacion(lcv) == str(override["target_io_numero"])
        ]

    unique = {candidate.id: candidate for candidate in candidatos}
    if len(unique) != 1:
        raise CommandError(
            f"Override manual IO {override['target_io_numero']}: "
            f"se esperaba un destino DB unico y se encontraron {len(unique)}"
        )
    lcv = next(iter(unique.values()))
    lg = lcv.liquidacion_general

    checks = {
        "numero": (_numero_liquidacion(lcv), str(override["target_io_numero"])),
        "expediente": (lg.expediente, override["target_expediente"]),
        "propietario": (_propietario_de(lcv), override["target_owner"]),
        "categoria": (str(lcv.categoria or ""), override["target_categoria"]),
        "visitas_programadas": (lcv.cantidad_visitas or 0, override["programadas"]),
    }
    differences = [
        f"{field}={actual!r} (esperado {expected!r})"
        for field, (actual, expected) in checks.items()
        if actual != expected
    ]
    inspector_cips = set(
        LiquidacionInspector.objects.filter(liquidacion=lcv).values_list(
            "inspector__perfil_ingeniero__cip", flat=True
        )
    )
    if override["cip"] not in inspector_cips:
        differences.append(
            f"inspector_cip={sorted(inspector_cips)!r} "
            f"(debe contener {override['cip']!r})"
        )

    if "continuidad_monto_acumulado" in override:
        try:
            continuidad = lcv.continuidad
        except LiquidacionContinuidadVisitas.DoesNotExist:
            continuidad = None
        if continuidad is None:
            differences.append("continuidad inexistente")
        else:
            monetary_checks = {
                "monto_acumulado": (
                    Decimal(continuidad.monto_acumulado),
                    override["continuidad_monto_acumulado"],
                ),
                "subtotal_credito": (
                    Decimal(continuidad.subtotal_credito),
                    override["continuidad_subtotal_credito"],
                ),
                "subtotal_diferencial": (
                    Decimal(lg.sub_total),
                    override["target_subtotal"],
                ),
            }
            differences.extend(
                f"{field}={actual!r} (esperado {expected!r})"
                for field, (actual, expected) in monetary_checks.items()
                if actual != expected
            )

    if differences:
        raise CommandError(
            f"Override manual IO {override['target_io_numero']} no cumple la "
            "identidad DB esperada: " + ", ".join(differences)
        )
    return lcv


def _dry_run_inspector(cip: str):
    """Resolve the inspector of a CIP without writing to the database."""
    perfil, _ = PerfilIngenieroCoreService().hydrate_perfil_from_cip(
        cip,
        dry_run=True,
        refresh_if_incomplete=True,
    )
    if perfil is None:
        return None
    return Inspector.objects.filter(perfil_ingeniero=perfil).first()


def _resolve_operativity_key(inspector, lcv) -> str:
    """Operativity that ends up attached to the IO link for this inspector.

    Links created by this command keep a null operativity (legacy style), so
    they are grouped together with the null group. A monthly receipt cannot mix
    two different operativities, so items are grouped by this key.
    """
    if inspector is None:
        return "SIN_INSPECTOR"
    link = (
        LiquidacionInspector.objects.filter(liquidacion=lcv, inspector=inspector)
        .select_related("inspector_operacion")
        .first()
    )
    if link is not None and link.inspector_operacion_id:
        return str(link.inspector_operacion_id)
    return "SIN_OPERATIVIDAD"


def _dry_run_inspector_status(cip: str, lcvs) -> str:
    """Validate whether the inspector setup exists or can be completed on apply."""
    perfil, status = PerfilIngenieroCoreService().hydrate_perfil_from_cip(
        cip,
        dry_run=True,
        refresh_if_incomplete=True,
    )
    if status == "ACTUALIZADO_DESDE_CIP" and perfil is not None and not perfil.capitulo_id:
        return "READY_AFTER_CIP_REFRESH"
    if perfil is None:
        return "READY_AFTER_CIP_HYDRATION" if status == "CREADO_DESDE_CIP" else status

    especialidad, especialidad_status = _especialidad_por_capitulo(perfil.capitulo_id)
    if especialidad is None:
        return especialidad_status
    inspector = Inspector.objects.filter(perfil_ingeniero=perfil).first()
    if inspector is None:
        return "READY_AFTER_INSPECTOR_SETUP"
    linked_ids = set(
        LiquidacionInspector.objects.filter(inspector=inspector, liquidacion__in=lcvs)
        .values_list("liquidacion_id", flat=True)
    )
    return "READY" if len(linked_ids) == len({lcv.id for lcv in lcvs}) else "READY_AFTER_INSPECTOR_SETUP"


class Command(BaseCommand):
    help = "Import historical monthly RH inspector workbooks; dry-run by default."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=str(DEFAULT_SOURCE))
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--report-path", default=None)
        parser.add_argument("--limit", type=int)
        parser.add_argument(
            "--period",
            required=True,
            help="Unico periodo a importar, en formato YYYY-MM.",
        )
        parser.add_argument(
            "--exclude-run-created-from",
            default=None,
            help="Preflight solamente: inicio inclusivo de una corrida a ignorar.",
        )
        parser.add_argument(
            "--exclude-run-created-to",
            default=None,
            help="Preflight solamente: fin exclusivo de una corrida a ignorar.",
        )
        parser.add_argument(
            "--exclude-run-expected-receipts",
            type=int,
            default=78,
            help="Cantidad exacta de RH que debe contener la ventana excluida.",
        )
        parser.add_argument(
            "--exclude-run-expected-opening-payments",
            type=int,
            default=286,
            help="Cantidad exacta de saldos de apertura de la ventana excluida.",
        )

    def handle(self, *args, **options):
        exclude_from_raw = options.get("exclude_run_created_from")
        exclude_to_raw = options.get("exclude_run_created_to")
        if exclude_from_raw and exclude_to_raw and not options["apply"]:
            exclude_from = _parse_exclusion_datetime(
                exclude_from_raw, "--exclude-run-created-from"
            )
            exclude_to = _parse_exclusion_datetime(
                exclude_to_raw, "--exclude-run-created-to"
            )
            receipts = ReciboHonorarioInspectorMensual.objects.filter(
                created_at__gte=exclude_from,
                created_at__lt=exclude_to,
            )
            opening = RegistroPagoInspector.objects.filter(
                recibo_mensual__isnull=True,
                created_at__gte=exclude_from,
                created_at__lt=exclude_to,
            )
            expected = (
                options["exclude_run_expected_receipts"],
                options["exclude_run_expected_opening_payments"],
            )
            actual = (receipts.count(), opening.count())
            if actual != expected:
                raise CommandError(
                    "La ventana excluida no coincide con la corrida esperada: "
                    f"actual={actual}, esperado={expected}"
                )
            with transaction.atomic():
                opening.delete()
                receipts.delete()
                result = self._handle(*args, **options)
                transaction.set_rollback(True)
                return result
        return self._handle(*args, **options)

    def _handle(self, *args, **options):
        requested_period = _parse_period(options["period"])
        exclude_from_raw = options.get("exclude_run_created_from")
        exclude_to_raw = options.get("exclude_run_created_to")
        if bool(exclude_from_raw) != bool(exclude_to_raw):
            raise CommandError(
                "--exclude-run-created-from y --exclude-run-created-to deben usarse juntos"
            )
        if options["apply"] and exclude_from_raw:
            raise CommandError("La exclusion de corrida es solo para dry-run")
        excluded_receipt_ids = set()
        excluded_payment_ids = set()
        if exclude_from_raw:
            exclude_from = _parse_exclusion_datetime(
                exclude_from_raw, "--exclude-run-created-from"
            )
            exclude_to = _parse_exclusion_datetime(
                exclude_to_raw, "--exclude-run-created-to"
            )
            if exclude_from >= exclude_to:
                raise CommandError("El inicio de exclusion debe ser anterior al fin")
            excluded_receipt_ids = set(
                ReciboHonorarioInspectorMensual.objects.filter(
                    created_at__gte=exclude_from,
                    created_at__lt=exclude_to,
                ).values_list("id", flat=True)
            )
            excluded_payment_ids = set(
                RegistroPagoInspector.objects.filter(
                    recibo_mensual_id__in=excluded_receipt_ids
                ).values_list("id", flat=True)
            )
            excluded_payment_ids.update(
                RegistroPagoInspector.objects.filter(
                    recibo_mensual__isnull=True,
                    created_at__gte=exclude_from,
                    created_at__lt=exclude_to,
                ).values_list("id", flat=True)
            )
        source = Path(options["source"])
        files = [source] if source.is_file() else sorted(source.glob("*.xlsx"))
        if not files:
            raise CommandError(f"No XLSX files found at {source}")
        if options["limit"]:
            files = files[:options["limit"]]
        report_path = Path(options["report_path"] or Path(__file__).resolve().parents[5] / "result" / "IO" / "legacy_rh_inspector_migration.csv")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        core = FinanzasCoreService()
        crear = RHInspectorMensualCrearFlujo(core, RHInspectorMensualCotizarFlujo(core))
        outcomes = []
        mapping_rows = []
        pending_rows = []
        inspector_cache = {}
        match_counts = Counter()
        monthly_rows_ready = 0
        monthly_receipts = 0
        monthly_visits_selected = 0
        monthly_visits_quoted = 0
        gross_subtotal_quoted = Decimal("0.00")
        composite_index = {}
        expediente_index = {}
        diagnostico_index = {"expedientes": set(), "por_propietario": {}, "por_propietario_distrito": {}}
        lcv_por_liquidacion = {}
        lcv_por_general_id = {}
        for lcv in LiquidacionPorCategoriaVisitas.objects.select_related(
            "liquidacion_general__proyecto__distrito", "liquidacion_general__inspeccion_obra"
        ):
            project = lcv.liquidacion_general.proyecto
            owner = project.nombre_propietario
            district = project.distrito.nombre if project.distrito else ""
            key = _composite_key(owner, district, lcv.cantidad_visitas)
            composite_index.setdefault(key, []).append(lcv)
            lcv_por_liquidacion.setdefault(lcv.liquidacion_general_id, lcv)
            lcv_por_general_id.setdefault(str(lcv.liquidacion_general_id), lcv)
            expediente = lcv.liquidacion_general.expediente
            if expediente:
                diagnostico_index["expedientes"].add(_match_text(expediente))
                expediente_index.setdefault(_match_expediente(expediente), []).append(lcv)
            clave_propietario = _match_text(owner)
            clave_distrito = _match_text(district)
            diagnostico_index["por_propietario"].setdefault(clave_propietario, []).append((clave_distrito, lcv.cantidad_visitas))
            diagnostico_index["por_propietario_distrito"].setdefault((clave_propietario, clave_distrito), []).append(lcv.cantidad_visitas)

        # Comprobantes indexados en memoria: (serie, numero NORMALIZADO) ->
        # [(expediente, lcv)]. El numero se indexa sin ceros a la izquierda
        # porque el legacy lo escribio con ceros de mas en unas planillas
        # (``B09-00006742``) y sin ellos en la base (``B09-0006742``): es el
        # mismo comprobante. El legacy reutilizo el mismo comprobante para dos
        # obras, asi que la coincidencia por comprobante sola no alcanza: hay
        # que mirar tambien el expediente.
        comprobante_index = {}
        for comp in LiquidacionComprobante.objects.filter(activo=True).select_related(
            "liquidacion_general"
        ):
            lcv = lcv_por_liquidacion.get(comp.liquidacion_general_id)
            if lcv is None:
                continue
            clave = _match_comprobante(comp.serie or "", comp.numero or "")
            comprobante_index.setdefault(clave, []).append(
                (_match_expediente(comp.liquidacion_general.expediente), lcv)
            )

        # Visitas efectivamente pagadas segun el sistema, leidas ANTES de que
        # esta corrida cree los registros de "pagadas hasta el mes anterior".
        # Se usan solo cuando la fila del Excel es aritmeticamente imposible.
        payment_rows = RegistroPagoInspector.objects.exclude(
            id__in=excluded_payment_ids
        )
        pagadas_db_por_lcv = dict(
            payment_rows.values_list(
                "liquidacion_por_categoria_visitas_id"
            ).annotate(total=Sum("inspecciones_pagadas"))
        )

        # Indice por numero de obra (con anio): el legacy partio una misma obra
        # en varias liquidaciones (una con las visitas ya pagadas y otras con
        # saldo). Si la liquidacion que le toca a una fila no tiene saldo, la
        # visita se puede facturar en otra de esa misma obra.
        obra_index = defaultdict(lambda: defaultdict(list))
        for lcv in LiquidacionPorCategoriaVisitas.objects.filter(
            liquidacion_general__tipo_liquidacion__codigo="INSPECCION_OBRA"
        ).select_related("liquidacion_general"):
            numero_obra, anio_obra = _dividir_expediente(
                lcv.liquidacion_general.expediente
            )
            if numero_obra:
                obra_index[numero_obra][anio_obra].append(lcv)

        for path in files:
            formula_ws = load_workbook(path, data_only=False).active
            values_ws = load_workbook(path, data_only=True).active
            header_row, headers = _headers(values_ws)
            period = _period(formula_ws, values_ws)
            cip_match = re.search(r"CIP\s*(\d+)", " ".join(_text(cell.value) for row in values_ws.iter_rows() for cell in row), re.I)
            if not header_row or not period or not cip_match:
                outcomes.append([path.name, "", "", "", "", "SKIPPED_TEMPLATE", "Missing headers, period, or CIP"])
                continue
            # El CIP del Excel puede venir con menos de 6 digitos; la base lo
            # guarda con cero a la izquierda y el flujo lo busca exacto.
            cip = str(cip_match.group(1)).zfill(6)[:6]
            if period != requested_period:
                outcomes.append([
                    path.name,
                    cip,
                    period[0],
                    period[1],
                    "",
                    "SKIPPED_PERIOD",
                    f"fuera de --period {requested_period[0]}-{requested_period[1]:02d}",
                ])
                continue
            ya_facturadas = _visitas_ya_facturadas(
                cip,
                period[0],
                period[1],
                excluded_receipt_ids=excluded_receipt_ids,
            )
            header_index = {value: index + 1 for index, value in enumerate(headers)}
            exp_col = next((column for name, column in header_index.items() if name.startswith("EXPEDIENTE")), None)
            comp_col = next((column for name, column in header_index.items() if "COMP" in name), None)
            month_col = next((column for name, column in header_index.items() if "INSP" in name and "MES" in name), None)
            prev_col = next((column for name, column in header_index.items() if "PAGADAS" in name), None)
            owner_col = next((column for name, column in header_index.items() if "ADMINISTR" in name), None)
            district_col = header_index.get("DISTRITO")
            assigned_visits_col = next((column for name, column in header_index.items() if "PROGRAM" in name), None)
            if not all((exp_col, comp_col, month_col, prev_col, owner_col, district_col, assigned_visits_col)):
                outcomes.append([path.name, cip, *period, "", "SKIPPED_TEMPLATE", "Missing required columns"])
                continue
            items = []
            rows = []
            used_lcv_ids = set()
            visitas_por_io = {}
            previas_por_io = {}
            filas_por_io = {}
            indices_por_io = {}
            lcv_por_id = {}
            io_obra_por_id = {}
            bruto_col = next(
                (column for name, column in header_index.items() if name.startswith("IMPORTE BRUTO")),
                None,
            )
            costo_col = next(
                (column for name, column in header_index.items() if name.startswith("COSTO")),
                None,
            )

            # Pre-pasada: reserva por coincidencia exacta (expediente +
            # comprobante). El legacy reutilizo el mismo comprobante para dos
            # obras distintas, asi que una fila cuya obra NO esta en la base no
            # puede quedarse con la liquidacion de la obra que si esta. La
            # coincidencia exacta tiene prioridad sobre la que solo cuadra por
            # comprobante.
            reservado_n1 = {}
            for fila_previa in range(header_row + 1, values_ws.max_row + 1):
                exp_previo = _text(values_ws.cell(fila_previa, exp_col).value)
                comp_previo = _text(values_ws.cell(fila_previa, comp_col).value)
                if not exp_previo or not comp_previo:
                    continue
                if exp_previo.upper() in {"TOTAL", "TOTALES", "SUB TOTAL", "SUBTOTAL"}:
                    continue
                serie_previa, numero_previo = (comp_previo.split("-", 1) + [""])[:2]
                clave_previa = _match_comprobante(serie_previa, numero_previo)
                exp_key_previa = _match_expediente(exp_previo)
                for exp_key, lcv_previo in comprobante_index.get(clave_previa, []):
                    if exp_key == exp_key_previa:
                        reservado_n1.setdefault(
                            lcv_previo.id,
                            {
                                "row": fila_previa,
                                "exp": exp_previo,
                                "comp": comp_previo,
                                "prog": _int(
                                    values_ws.cell(fila_previa, assigned_visits_col).value
                                ),
                            },
                        )
                        break

            def registrar_equivalencia(source_row, expediente, comprobante, owner, district, programadas, visitas_mes, previas, match_type, lcv, estado, motivo=""):
                registro = [
                    path.name, cip, period[0], period[1], source_row,
                    expediente, comprobante, owner, district, programadas, visitas_mes, previas,
                    match_type or "", estado, motivo,
                    _numero_liquidacion(lcv),
                    str(lcv.id) if lcv is not None else "",
                    lcv.liquidacion_general.expediente if lcv is not None else "",
                    lcv.categoria if lcv is not None else "",
                    lcv.cantidad_visitas if lcv is not None else "",
                ]
                mapping_rows.append(registro)
                if estado != "ASIGNADO":
                    pending_rows.append(registro)

            for row in range(header_row + 1, values_ws.max_row + 1):
                expediente = _text(values_ws.cell(row, exp_col).value)
                comprobante = _text(values_ws.cell(row, comp_col).value)
                if not expediente or not comprobante:
                    continue
                if expediente.upper() in {"TOTAL", "TOTALES", "SUB TOTAL", "SUBTOTAL"}:
                    continue
                owner = _text(values_ws.cell(row, owner_col).value)
                district = _text(values_ws.cell(row, district_col).value)
                visitas_mes = _int(values_ws.cell(row, month_col).value)
                previas = _int(values_ws.cell(row, prev_col).value)
                assigned_visits = _int(values_ws.cell(row, assigned_visits_col).value)
                importe_bruto = (
                    _decimal(values_ws.cell(row, bruto_col).value)
                    if bruto_col
                    else None
                )
                costo_por_visita = (
                    _decimal(values_ws.cell(row, costo_col).value)
                    if costo_col
                    else None
                )
                serie, numero = (comprobante.split("-", 1) + [""])[:2]
                candidatos = []
                match_type = ""
                clave_comprobante = _match_comprobante(serie, numero)
                clave_expediente = _match_expediente(expediente)
                entradas_comprobante = comprobante_index.get(clave_comprobante, [])
                manual_override = _manual_override_for_row(
                    path.name,
                    cip,
                    expediente,
                    comprobante,
                    assigned_visits,
                    visitas_mes,
                    costo_por_visita,
                    importe_bruto,
                )
                if manual_override:
                    candidatos = [
                        _resolve_manual_override(
                            manual_override,
                            lcv_por_general_id,
                            comprobante_index,
                        )
                    ]
                    match_type = (
                        f"MANUAL_OVERRIDE_REPORTED_ROW_"
                        f"{manual_override['reported_row']}"
                    )
                # Nivel 1: expediente + comprobante (el expediente se compara
                # normalizado: el legacy escribio 24393 y 024393 para la misma
                # obra).
                por_expediente_y_comprobante = [
                    lcv
                    for exp_key, lcv in entradas_comprobante
                    if exp_key == clave_expediente
                ]
                # El propietario es la identidad de la obra: si el candidato
                # es de OTRO propietario, el comprobante o el expediente que
                # coincidieron son de otra obra (el legacy reutilizo ambos).
                por_expediente_y_comprobante = [
                    lcv
                    for lcv in por_expediente_y_comprobante
                    if _propietario_compatible(owner, _propietario_de(lcv))
                ]
                if not candidatos and len(por_expediente_y_comprobante) == 1:
                    candidato_n1 = por_expediente_y_comprobante[0]
                    reserva = reservado_n1.get(candidato_n1.id)
                    misma_obra = (
                        reserva is not None
                        and reserva["row"] != row
                        and _misma_obra(
                            expediente,
                            comprobante,
                            assigned_visits,
                            reserva["exp"],
                            reserva["comp"],
                            reserva["prog"],
                        )
                    )
                    if reserva is None or reserva["row"] == row or misma_obra:
                        candidatos = [candidato_n1]
                        match_type = "EXPEDIENTE_COMPROBANTE"
                    # si la reserva es de otra obra, se sigue al nivel 2
                elif not candidatos and len(por_expediente_y_comprobante) > 1:
                    candidatos = list(por_expediente_y_comprobante)
                    match_type = "EXPEDIENTE_COMPROBANTE_AMBIGUO"
                # Nivel 1b: el comprobante es el mismo (normalizado) y el
                # expediente esta escrito de otra forma (sin el anio, con I en
                # vez de 1, con dos expedientes separados por /). Solo se acepta
                # si el comprobante es UNICO en la base y el propietario
                # coincide: si no, la fila queda sin liquidacion.
                if not candidatos and len(entradas_comprobante) == 1:
                    candidato_1b = entradas_comprobante[0][1]
                    lg_candidato = candidato_1b.liquidacion_general
                    owner_ok = _propietario_compatible(owner, _propietario_de(candidato_1b))
                    if owner_ok and _expediente_compatible(
                        expediente, lg_candidato.expediente
                    ):
                        candidatos = [candidato_1b]
                        match_type = "COMPROBANTE_EXPEDIENTE_COMPATIBLE"
                # Nivel 2: el comprobante es unico en la base. Se descarta si ya
                # lo tomo otra fila de este libro o si esta reservado para la
                # fila que si tiene la coincidencia exacta por expediente
                # (el legacy reutilizo el mismo comprobante para dos obras).
                if not candidatos:
                    libres = [
                        lcv
                        for _exp_key, lcv in entradas_comprobante
                        if lcv.id not in used_lcv_ids
                        and reservado_n1.get(lcv.id, row) == row
                        and _propietario_compatible(owner, _propietario_de(lcv))
                    ]
                    if len(libres) == 1:
                        candidatos = list(libres)
                        match_type = "COMPROBANTE"
                    elif len(libres) > 1:
                        candidatos = list(libres)
                        match_type = "COMPROBANTE_AMBIGUO"
                # Nivel 3: el expediente es unico en la base (aun sin comprobante).
                # Solo se acepta si ademas coincide el numero de inspecciones
                # programadas: el mismo expediente puede tener varias
                # liquidaciones (distintas obras con el mismo numero de obra).
                if not candidatos:
                    por_expediente = [
                        c
                        for c in expediente_index.get(clave_expediente, [])
                        if (c.cantidad_visitas or 0) == (assigned_visits or 0)
                        and c.id not in used_lcv_ids
                        and reservado_n1.get(c.id, row) == row
                        and _propietario_compatible(owner, _propietario_de(c))
                    ]
                    if len(por_expediente) == 1:
                        candidatos = list(por_expediente)
                        match_type = "EXPEDIENTE"
                    elif len(por_expediente) > 1:
                        candidatos = list(por_expediente)
                        match_type = "EXPEDIENTE_AMBIGUO"
                # Nivel 4: propietario + distrito + inspecciones programadas
                if not candidatos:
                    composite = _composite_matches(
                        composite_index,
                        owner,
                        district,
                        assigned_visits,
                        used_lcv_ids,
                    )
                    if len(composite) == 1:
                        candidatos = composite
                        match_type = "COMPOSITE"
                    elif len(composite) > 1:
                        candidatos = composite
                        match_type = "COMPOSITE_AMBIGUO"
                if not candidatos:
                    # Ultimo intento: el comprobante o el expediente coinciden pero
                    # la liquidacion es de OTRO propietario. No se factura ahi:
                    # seria cobrar una obra por otra.
                    razones = []
                    for _exp_key, lcv in entradas_comprobante:
                        if _propietario_compatible(owner, _propietario_de(lcv)):
                            continue
                        razones.append(
                            f"N\u00b0 {_numero_liquidacion(lcv)} es de "
                            f"'{_propietario_de(lcv)}'"
                        )
                    if razones and len(entradas_comprobante) == 1:
                        motivo_extra = (
                            "El comprobante coincide pero la liquidacion es de otra obra "
                            f"({'; '.join(razones)}). No se factura para no imputar el "
                            "trabajo a una obra que no es."
                        )
                    else:
                        motivo_extra = ""
                    outcomes.append([path.name, cip, period[0], period[1], row, "NO_MATCH_COMPROBANTE", f"{expediente} | {comprobante}"])
                    registrar_equivalencia(
                        row, expediente, comprobante, owner, district, assigned_visits,
                        visitas_mes, previas, match_type, None, "NO_MATCH_COMPROBANTE",
                        (motivo_extra + " " if motivo_extra else "")
                        + _diagnostico_sin_match(
                            expediente, owner, district, assigned_visits, diagnostico_index
                        ),
                    )
                    continue
                # Resolucion de ambiguedad: de los candidatos se queda el que
                # coincide en propietario, distrito, visitas y importe bruto.
                if len(candidatos) > 1:
                    filtrados = [
                        c for c in candidatos
                        if _candidato_coincide(c, owner, district, assigned_visits, importe_bruto)
                    ]
                    if len(filtrados) == 1:
                        candidatos = filtrados
                        match_type = match_type.replace("_AMBIGUO", "") + "_RESUELTO"
                if len(candidatos) > 1:
                    estado_ambiguo = (
                        "AMBIGUOUS_COMPROBANTE"
                        if match_type.startswith("COMPROBANTE")
                        else "AMBIGUOUS_COMPOSITE"
                        if match_type.startswith("COMPOSITE")
                        else "AMBIGUOUS_EXPEDIENTE"
                    )
                    outcomes.append([
                        path.name, cip, period[0], period[1], row,
                        estado_ambiguo, f"{expediente} | {comprobante} | {len(candidatos)} candidatos",
                    ])
                    registrar_equivalencia(
                        row, expediente, comprobante, owner, district, assigned_visits,
                        visitas_mes, previas, match_type, None, estado_ambiguo,
                        f"Hay {len(candidatos)} liquidaciones IO posibles y ninguna coincide "
                        "con los datos del Excel (propietario, distrito, visitas e importe): "
                        "no se puede decidir cual es.",
                    )
                    continue
                lcv = candidatos[0]
                if not lcv:
                    outcomes.append([path.name, cip, period[0], period[1], row, "NO_IO", expediente])
                    registrar_equivalencia(
                        row, expediente, comprobante, owner, district, assigned_visits,
                        visitas_mes, previas, match_type, None, "NO_IO",
                        "La liquidacion existe en la base pero no tiene el detalle de "
                        "visitas IO que necesita el calculo de honorarios.",
                    )
                    continue
                # Si la liquidacion candidata ya tiene TODAS sus visitas pagadas
                # (saldo 0) pero la misma obra tiene otra liquidacion con
                # saldo, se factura en esa: el legacy partio una misma obra en
                # varias liquidaciones (una agotada + otras con saldo).
                if visitas_mes:
                    saldo_candidato = (lcv.cantidad_visitas or 0) - (
                        pagadas_db_por_lcv.get(lcv.id, 0) or 0
                    )
                    if _should_shift_to_alternate_liquidacion(
                        saldo_candidato,
                        visitas_mes,
                        ya_facturadas.get(str(lcv.id), 0),
                    ):
                        numero_obra, anio_obra = _dividir_expediente(
                            lcv.liquidacion_general.expediente
                        )
                        alternativas = _misma_obra_por_numero(
                            numero_obra,
                            anio_obra,
                            obra_index,
                            used_lcv_ids | {lcv.id},
                        )
                        con_saldo = [
                            alt
                            for alt in alternativas
                            if (alt.cantidad_visitas or 0)
                            - (pagadas_db_por_lcv.get(alt.id, 0) or 0)
                            >= visitas_mes
                            and _propietario_compatible(
                                owner, _propietario_de(alt)
                            )
                        ]
                        if len(con_saldo) == 1:
                            lcv = con_saldo[0]
                            match_type = match_type + "_MISMA_OBRA_OTRA_LIQ"
                match_counts[match_type] += 1
                lcv_por_id[lcv.id] = lcv
                if lcv.id in used_lcv_ids:
                    obra_previa = io_obra_por_id.get(lcv.id)
                    misma_obra = obra_previa is not None and _misma_obra(
                        expediente,
                        comprobante,
                        assigned_visits,
                        obra_previa[0],
                        obra_previa[1],
                        obra_previa[2],
                    )
                    if misma_obra:
                        # El Excel reparte las visitas del mes de una MISMA obra
                        # en varias filas (mismo expediente y mismo comprobante):
                        # se SUMAN y se factura una sola vez.
                        visitas_por_io[lcv.id] = visitas_por_io.get(lcv.id, 0) + visitas_mes
                        filas_por_io.setdefault(lcv.id, []).append(row)
                        indices_por_io.setdefault(lcv.id, []).append(len(mapping_rows))
                        rows.append((row, lcv, previas, 0))
                        registrar_equivalencia(
                            row, expediente, comprobante, owner, district, assigned_visits,
                            visitas_mes, previas, match_type, lcv, "ASIGNADO",
                            "Visitas agregadas a la misma obra: otra fila de este Excel "
                            "ya la tomo (mismo expediente y mismo comprobante). Se factura "
                            "la suma de las dos filas.",
                        )
                        continue
                    # Obra DISTINTA que comparte el comprobante con otra ya
                    # facturada: se reporta, no se factura dos veces la misma.
                    filas_por_io.setdefault(lcv.id, []).append(row)
                    indices_por_io.setdefault(lcv.id, []).append(len(mapping_rows))
                    registrar_equivalencia(
                        row, expediente, comprobante, owner, district, assigned_visits,
                        visitas_mes, previas, match_type, lcv, "DUPLICATE_IO",
                        "La liquidacion IO ya fue asignada a otra fila de este libro: el "
                        "Excel reutilizo el mismo comprobante para dos obras distintas y "
                        "en la base solo esta una de las dos.",
                    )
                    continue
                used_lcv_ids.add(lcv.id)
                io_obra_por_id[lcv.id] = (expediente, comprobante, assigned_visits)
                visitas_por_io[lcv.id] = visitas_mes
                previas_por_io[lcv.id] = previas
                filas_por_io.setdefault(lcv.id, []).append(row)
                indices_por_io.setdefault(lcv.id, []).append(len(mapping_rows))
                rows.append((row, lcv, previas, visitas_mes))
                registrar_equivalencia(row, expediente, comprobante, owner, district, assigned_visits, visitas_mes, previas, match_type, lcv, "ASIGNADO")
                if visitas_mes:
                    monthly_rows_ready += 1
            # Idempotencia por CONTENIDO: una liquidacion ya facturada en un
            # recibo de este inspector, periodo y mes no se vuelve a facturar.
            # Dos libros distintos pueden compartir inspector y periodo (p.ej. el
            # mismo inspector con dos planillas), asi que la clave no puede ser
            # solo (inspector, periodo, mes).
            # Control de saldo por liquidacion: si una linea no alcanza, se
            # excluye SOLO esa linea (el resto del libro se migra igual).
            for lcv_id, indices in indices_por_io.items():
                lcv_obj = lcv_por_id[lcv_id]
                visitas_total = visitas_por_io.get(lcv_id, 0)
                previas_total = previas_por_io.get(lcv_id, 0)
                if not visitas_total:
                    continue
                facturadas = ya_facturadas.get(str(lcv_id), 0)
                if facturadas >= visitas_total:
                    # Ya esta facturada en un recibo de este mes: no se toca.
                    for indice in indices:
                        mapping_rows[indice][13] = "ASIGNADO"
                        mapping_rows[indice][14] = (
                            "Ya facturada en el recibo RH de este inspector, "
                            "periodo y mes."
                        )
                    continue
                programadas = lcv_obj.cantidad_visitas or 0
                saldo, previas_efectivas, nota_saldo = _saldo_por_liquidacion(
                    programadas,
                    previas_total,
                    visitas_total,
                    pagadas_db_por_lcv.get(lcv_id, 0) or 0,
                )
                if nota_saldo:
                    # Se registra el valor real del sistema, no el imposible
                    # del Excel: de lo contrario el flujo de facturacion veria
                    # el saldo ya consumido y rechazaria la linea.
                    previas_por_io[lcv_id] = previas_efectivas
                if visitas_total > saldo:
                    for indice in indices:
                        mapping_rows[indice][13] = "REJECTED_SALDO"
                        mapping_rows[indice][14] = (
                            f"Las visitas del mes ({visitas_total}) superan el saldo disponible "
                            f"(programadas {lcv_obj.cantidad_visitas} - ya pagadas {previas_total} = {saldo}). "
                            "Es una inconsistencia del Excel."
                        )
                        pending_rows.append(mapping_rows[indice])
                    continue
                if nota_saldo:
                    for indice in indices:
                        mapping_rows[indice][14] = (
                            f"{mapping_rows[indice][14]} {nota_saldo}".strip()
                        )
                if facturadas:
                    # Factura solo el_delta que falta: la parte ya facturada
                    # esta en otro recibo de este mes.
                    for indice in indices:
                        mapping_rows[indice][14] = (
                            f"{mapping_rows[indice][14]} Parcial: {facturadas} de "
                            f"{visitas_total} visitas ya estaban facturadas; se "
                            "cobra solo la diferencia.".strip()
                        )
                items.append({
                    "liquidacion_categoria_visitas_id": str(lcv_id),
                    "cantidad_visitas": visitas_total - facturadas,
                })
            if not items:
                if ya_facturadas:
                    outcomes.append([
                        path.name, cip, period[0], period[1], "",
                        "YA_IMPORTADO", "recibo existente (visitas ya facturadas)",
                    ])
                else:
                    outcomes.append([path.name, cip, period[0], period[1], "", "NO_MONTHLY_VISITS", "No valid rows"])
                continue
            # Solo se facturan las liquidaciones de este lote; el resto ya
            # estaba facturado y no se vuelve a tocar.
            ids_facturan = {item["liquidacion_categoria_visitas_id"] for item in items}
            visitas_por_io = {
                k: v for k, v in visitas_por_io.items() if str(k) in ids_facturan
            }
            previas_por_io = {
                k: v for k, v in previas_por_io.items() if str(k) in ids_facturan
            }
            payload = RHInspectorCotizarIn(cip=cip, periodo=period[0], mes=period[1], items=items)
            monthly_visits_selected += sum(
                item["cantidad_visitas"] for item in items
            )
            outcome_status = "IMPORTED" if options["apply"] else "READY"
            try:
                if options["apply"]:
                    with transaction.atomic():
                        inspector, inspector_status = _ensure_billed_inspector_ios(
                            cip,
                            rows,
                            cache=inspector_cache,
                        )
                        if inspector is None:
                            raise CommandError(f"Inspector {cip}: {inspector_status}")
                        for lcv_id, previas in previas_por_io.items():
                            if previas:
                                lcv_obj = lcv_por_id.get(lcv_id)
                                if lcv_obj is None:
                                    continue
                                RegistroPagoInspector.objects.get_or_create(liquidacion_por_categoria_visitas=lcv_obj, periodo=period[0], mes=1, recibo_mensual=None, defaults={"inspecciones_pagadas": previas, "fecha_registro": date(period[0], 1, 1)})
                        groups = defaultdict(list)
                        for lcv_id, visitas_total in visitas_por_io.items():
                            if not visitas_total:
                                continue
                            lcv_obj = lcv_por_id.get(lcv_id)
                            if lcv_obj is None:
                                continue
                            groups[_resolve_operativity_key(inspector, lcv_obj)].append(
                                (lcv_obj, visitas_total)
                            )
                        # El flujo tolera items sin operatividad junto a UNA sola
                        # operatividad, asi que el grupo nulo se fusiona con el
                        # primero para no partir el RH sin necesidad.
                        if len(groups) > 1 and "SIN_OPERATIVIDAD" in groups:
                            nulo = groups.pop("SIN_OPERATIVIDAD")
                            groups[next(iter(groups))].extend(nulo)
                        for operativity_key, group in groups.items():
                            result = crear.crear(
                                RHInspectorCotizarIn(
                                    cip=cip,
                                    periodo=period[0],
                                    mes=period[1],
                                    # Se pasan dicts y no instancias: al anidar
                                    # una instancia en el payload, Pydantic la
                                    # reconstruye y marca TODOS sus campos como
                                    # enviados, incluido ``expediente``. El flujo
                                    # interpreta ese campo vacio como "limpiar" y
                                    # borraria el expediente de la liquidacion.
                                    items=[
                                        {
                                            "liquidacion_categoria_visitas_id": str(lcv.id),
                                            "cantidad_visitas": visitas_mes,
                                        }
                                        for lcv, visitas_mes in group
                                    ],
                                ),
                                allow_existing_io_inspector=True,
                            )
                            monthly_receipts += 1
                            monthly_visits_quoted += sum(
                                item.inspecciones_liquidadas for item in result.items
                            )
                            gross_subtotal_quoted += Decimal(
                                str(result.totales.sub_total)
                            )
                else:
                    inspector = _dry_run_inspector(cip)
                    operativity_groups = {
                        _resolve_operativity_key(inspector, lcv)
                        for _, lcv, _, visitas_mes in rows
                        if visitas_mes
                    }
                    monthly_receipts += len(operativity_groups - {"SIN_OPERATIVIDAD"}) or 1
                    setup_status = _dry_run_inspector_status(
                        cip,
                        [
                            lcv
                            for _, lcv, _, visitas_mes in rows
                            if visitas_mes and str(lcv.id) in ids_facturan
                        ],
                    )
                    if setup_status != "READY":
                        if setup_status.startswith("READY_AFTER_"):
                            outcome_status = setup_status
                        else:
                            raise CommandError(f"Inspector {cip}: {setup_status}")
                    result = RHInspectorMensualCotizarFlujo(core).cotizar(
                        payload,
                        allow_existing_io_inspector=True,
                    )
                    monthly_visits_quoted += sum(
                        item.inspecciones_liquidadas for item in result.items
                    )
                    gross_subtotal_quoted += Decimal(str(result.totales.sub_total))
                outcomes.append([
                    path.name, cip, period[0], period[1], "",
                    outcome_status,
                    f"{len(items)} monthly rows",
                ])
            except Exception as exc:
                outcomes.append([path.name, cip, period[0], period[1], "", "REJECTED", str(exc)])

        with report_path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(["WORKBOOK", "CIP", "YEAR", "MONTH", "SOURCE_ROW", "STATUS", "DETAIL"])
            writer.writerows(outcomes)
        mapping_path = report_path.with_name(f"{report_path.stem}_equivalencia.csv")
        equivalencia_headers = [
            "WORKBOOK", "CIP", "YEAR", "MONTH", "SOURCE_ROW",
            "EXPEDIENTE_EXCEL", "COMPROBANTE_EXCEL", "PROPIETARIO", "DISTRITO",
            "VISITAS_PROGRAMADAS", "VISITAS_MES", "VISITAS_PREVIAS",
            "TIPO_EMPAIREJAMIENTO", "ESTADO", "MOTIVO",
            "IO_NUMERO", "LIQUIDACION_IO_ID", "IO_EXPEDIENTE", "IO_CATEGORIA",
            "IO_VISITAS_DB",
        ]
        with mapping_path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(equivalencia_headers)
            writer.writerows(mapping_rows)
        pendientes_path = report_path.with_name(f"{report_path.stem}_pendientes.csv")
        with pendientes_path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(equivalencia_headers)
            writer.writerows(pending_rows)
        counts = Counter(row[5] for row in outcomes)
        self.stdout.write(f"Mode: {'APPLY' if options['apply'] else 'DRY-RUN'}")
        self.stdout.write(f"Report: {report_path}")
        self.stdout.write(f"Equivalence report: {mapping_path}")
        self.stdout.write(f"Pending rows report: {pendientes_path}")
        self.stdout.write(f"Pending rows: {len(pending_rows)}")
        self.stdout.write(f"Outcomes: {dict(counts)}")
        self.stdout.write(f"Matched IO rows: {dict(match_counts)}")
        self.stdout.write(f"Matched IO rows with monthly visits: {monthly_rows_ready}")
        self.stdout.write(f"Monthly receipts to create (one per operativity): {monthly_receipts}")
        self.stdout.write(
            f"Monthly visits selected/quoted: {monthly_visits_selected}/"
            f"{monthly_visits_quoted}"
        )
        self.stdout.write(
            f"Gross subtotal quoted: {gross_subtotal_quoted.quantize(Decimal('0.01'))}"
        )
        self.stdout.write(f"Equivalence rows: {len(mapping_rows)}")
