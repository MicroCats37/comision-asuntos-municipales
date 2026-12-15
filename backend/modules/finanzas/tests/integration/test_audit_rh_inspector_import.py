"""Pruebas focalizadas del comando ``audit_rh_inspector_import``.

La auditoria de la recreacion RH mensual de inspectores debe:

- Clasificar correctamente las filas que no se pudieron importar: una fila con
  ``VISITAS_MES = 0`` es historica / no facturable, NO una incidencia de
  facturacion; solo el comprobante reutilizado, la ambiguedad y las
  contradicciones de datos con la base son incidencias reales.
- Generar un Excel con las hojas esperadas, filas correctas, formulas vivas,
  sin celdas de error, con autofiltro y paneles congelados.
- Fallar (y dejar evidencia en disco) cuando un invariante exacto no se
  cumple.
- Ser estrictamente READ-ONLY: nunca escribe en la base de datos.

El fixture sintetico reproduce EXACTAMENTE los invariantes confirmados de la
corrida real (55 RH, 360 detalles, 833 visitas, 3448 filas de equivalencia,
131 pendientes, los tres overrides y Carrasco), de modo que el comando debe
reportar APROBADO.
"""

from __future__ import annotations

import csv
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from openpyxl import load_workbook

from modules.finanzas.management.commands.audit_rh_inspector_import import (
    ARCHIVO_EQUIVALENCIA,
    ARCHIVO_FINAL,
    ARCHIVO_IDEMPOTENCIA,
    ARCHIVO_MANIFIESTO_ORIGINAL,
    ARCHIVO_MANIFIESTO_PARCIAL,
    ARCHIVO_PENDIENTES,
    CLASIFICACION_AMBIGUEDAD,
    CLASIFICACION_COMPROBANTE_ENTRE_OBRAS,
    CLASIFICACION_COMPROBANTE_REUTILIZADO,
    CLASIFICACION_DATOS_INCONSISTENTES,
    CLASIFICACION_HISTORICA,
    CLASIFICACION_RELLENO,
    _clasificar_pendiente,
    _sha256_manifiesto,
)
from modules.finanzas.management.commands.audit_rh_inspector_import import (
    Command as AuditCommand,
)

HOJAS_ESPERADAS = [
    "Resumen",
    "RH Importados",
    "Visitas Importadas",
    "No Importado",
    "Saldos Futuros",
    "Correspondencia",
    "Validaciones",
    "Manifiestos",
    "Leyenda",
]

CABECERA_EQUIVALENCIA = [
    "WORKBOOK", "CIP", "YEAR", "MONTH", "SOURCE_ROW",
    "EXPEDIENTE_EXCEL", "COMPROBANTE_EXCEL", "PROPIETARIO", "DISTRITO",
    "VISITAS_PROGRAMADAS", "VISITAS_MES", "VISITAS_PREVIAS",
    "TIPO_EMPAIREJAMIENTO", "ESTADO", "MOTIVO",
    "IO_NUMERO", "LIQUIDACION_IO_ID", "IO_EXPEDIENTE", "IO_CATEGORIA",
    "IO_VISITAS_DB",
]

VISITAS_TOTALES = 833
MONTO_TOTAL = Decimal("281331.20")
DESCUENTO_TOTAL = Decimal("48532.87")
HONORARIOS_TOTAL = Decimal("232798.33")

#: (io_numero, cip, visitas, costo, base, monto) de las tres lineas legacy.
OVERRIDES = (
    (38, "081225", 2, "484.00", "4356.00", "968.00"),
    (10509, "063986", 1, "484.00", "1452.00", "484.00"),
    (10749, "096404", 1, "231.00", "462.00", "231.00"),
)
CARRASCO_IO = 12
CARRASCO_CIP = "008272"
CARRASCO_COSTO = "475.20"
CARRASCO_MONTO = "5702.40"


# ─────────────────────────────────────────────────────────────────────────────
# Construccion del estado sintetico
# ─────────────────────────────────────────────────────────────────────────────


def _perfil(cip: str, nombre: str) -> SimpleNamespace:
    return SimpleNamespace(cip=cip, nombre_completo=nombre)


def _recibo(identificador: str, cip: str, nombre: str, operatividad_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=identificador,
        numero=None,
        periodo=2026,
        mes=11,
        sub_total=Decimal("0.00"),
        descuento=Decimal("0.00"),
        honorarios=Decimal("0.00"),
        tasa_descuento=Decimal("0.172520"),
        inspector_operacion_id=operatividad_id,
        inspector=SimpleNamespace(
            id=f"ins-{cip}",
            perfil_ingeniero=_perfil(cip, nombre),
        ),
    )


def _detalle(identificador: str, recibo, lcv_id: str, io_numero: int, visitas: int, costo: str, base: str, monto: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=identificador,
        recibo_mensual=recibo,
        recibo_mensual_id=recibo.id,
        liquidacion_por_categoria_visitas_id=lcv_id,
        liquidacion_por_categoria_visitas=SimpleNamespace(
            id=lcv_id,
            cantidad_visitas=10,
            categoria="4",
            liquidacion_general=SimpleNamespace(
                id=f"lg-{lcv_id}",
                expediente=f"{io_numero}-2026",
                proyecto=SimpleNamespace(
                    nombre_propietario="ACME S.A.C.",
                    distrito=SimpleNamespace(nombre="LIMA"),
                ),
                inspeccion_obra=SimpleNamespace(numero=io_numero),
            ),
        ),
        inspecciones_liquidadas=visitas,
        costo_por_inspeccion=Decimal(costo),
        importe_bruto=Decimal(base),
        sub_total=Decimal(monto),
        descuento=Decimal("0.00"),
        honorarios=Decimal(monto),
    )


def _pago(identificador: str, lcv_id: str, recibo, visitas: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=identificador,
        liquidacion_por_categoria_visitas_id=lcv_id,
        periodo=2026,
        mes=11,
        inspecciones_pagadas=visitas,
        recibo_mensual_id=recibo.id if recibo is not None else None,
        recibo_mensual=recibo,
    )


def _plan_rh() -> list[dict]:
    """55 RH, 53 CIP, 54 libros: un CIP con dos planillas y uno con dos operatividades."""
    plan: list[dict] = []
    for io_numero, cip, _visitas, _costo, _base, _monto in OVERRIDES:
        plan.append({"cip": cip, "libro": f"Libro {cip}.xlsx", "operatividad": f"CAM{cip}4"})
    plan.append({"cip": CARRASCO_CIP, "libro": f"Libro {CARRASCO_CIP}.xlsx", "operatividad": f"CAM{CARRASCO_CIP}4"})
    # CIP con dos planillas -> dos RH.
    plan.append({"cip": "050194", "libro": "Libro Parraga.xlsx", "operatividad": "CAM0501944"})
    plan.append({"cip": "050194", "libro": "Libro Pena.xlsx", "operatividad": None})
    # CIP con una planilla pero dos operatividades -> dos RH.
    plan.append({"cip": "189162", "libro": " Libro Quispe.xlsx".strip(), "operatividad": "CAM1891622"})
    plan.append({"cip": "189162", "libro": "Libro Quispe.xlsx", "operatividad": "CAM1891623"})
    for indice in range(47):
        cip = f"{200000 + indice:06d}"
        plan.append({"cip": cip, "libro": f"Libro {cip}.xlsx", "operatividad": f"CAM{cip}4"})
    return plan


def _plan_detalles() -> list[dict]:
    """360 detalles con 833 visitas y S/ 281331.20 de monto total."""
    detalles: list[dict] = []
    for io_numero, cip, visitas, costo, base, monto in OVERRIDES:
        detalles.append(
            {
                "rh": cip,
                "io": io_numero,
                "visitas": visitas,
                "costo": costo,
                "base": base,
                "monto": monto,
            }
        )
    detalles.append(
        {
            "rh": CARRASCO_CIP,
            "io": CARRASCO_IO,
            "visitas": CARRASCO_IO,
            "costo": CARRASCO_COSTO,
            "base": CARRASCO_MONTO,
            "monto": CARRASCO_MONTO,
        }
    )
    # 356 detalles genericos: 817 visitas y S/ 273945.80.
    restante_visitas = VISITAS_TOTALES - sum(d["visitas"] for d in detalles)
    restante_monto = MONTO_TOTAL - sum(Decimal(d["monto"]) for d in detalles)
    assert restante_visitas == 817
    assert restante_monto == Decimal("273945.80")

    genericos = 356
    con_tres = restante_visitas - 2 * genericos  # 105
    assert con_tres == 105
    for indice in range(genericos):
        visitas = 3 if indice < con_tres else 2
        if indice == genericos - 1:
            # Ultimo detalle absorbe el residuo para cuadrar el total al centavo.
            costo, monto = "460.40", "920.80"
        else:
            costo, monto = "335.00", f"{Decimal('335.00') * visitas}"
        detalles.append(
            {
                "rh": f"GENERICO-{indice}",
                "io": 1000 + indice,
                "visitas": visitas,
                "costo": costo,
                "base": "3350.00",
                "monto": monto,
            }
        )
    assert sum(d["visitas"] for d in detalles) == VISITAS_TOTALES
    assert sum(Decimal(d["monto"]) for d in detalles) == MONTO_TOTAL
    return detalles


def _estado_db(corruptas: bool = False) -> dict:
    """Estado de base sintetico que satisface (o rompe) los invariantes."""
    plan = _plan_rh()
    detalles_plan = _plan_detalles()

    recibos: list[SimpleNamespace] = []
    operatividades: dict[str, SimpleNamespace] = {}
    for indice, entrada in enumerate(plan):
        recibo = _recibo(f"rh-{indice}", entrada["cip"], f"INSPECTOR {indice:02d}", entrada["operatividad"])
        if entrada["operatividad"]:
            operatividades[entrada["operatividad"]] = SimpleNamespace(
                numero_registro=entrada["operatividad"],
                tipo_liquidacion=SimpleNamespace(nombre="Edificacion"),
            )
        recibos.append(recibo)
        entrada["recibo"] = recibo

    # Los detalles genericos se reparten entre los RH que no son los cuatro
    # especiales (los overrides y Carrasco tienen uno cada uno).
    rh_genericos = plan[4:]
    genericos = [d for d in detalles_plan if d["rh"].startswith("GENERICO-")]
    por_rh: dict[int, list[dict]] = {indice: [] for indice in range(len(rh_genericos))}
    for indice, detalle in enumerate(genericos):
        destino = indice % len(rh_genericos)
        por_rh[destino].append(detalle)

    detalles: list[SimpleNamespace] = []
    pagos: list[SimpleNamespace] = []
    pagos_por_detalle: dict[str, list[SimpleNamespace]] = {}
    equivalencia_asignado: list[list[str]] = []

    def _agregar(entrada_rh: dict, detalle_plan: dict, lcv_id: str, io_numero: int) -> None:
        recibo = entrada_rh["recibo"]
        detalle = _detalle(
            f"det-{lcv_id}",
            recibo,
            lcv_id,
            io_numero,
            detalle_plan["visitas"],
            detalle_plan["costo"],
            detalle_plan["base"],
            detalle_plan["monto"],
        )
        detalles.append(detalle)
        pago = _pago(f"pago-{lcv_id}", lcv_id, recibo, detalle_plan["visitas"])
        pagos.append(pago)
        pagos_por_detalle[lcv_id] = [pago]
        equivalencia_asignado.append(
            [
                entrada_rh["libro"],
                entrada_rh["cip"],
                "2026",
                "11",
                str(len(equivalencia_asignado) + 1),
                f"{io_numero}-2026",
                f"F01-{len(equivalencia_asignado) + 1:08d}",
                "ACME S.A.C.",
                "LIMA",
                "10",
                str(detalle_plan["visitas"]),
                "0",
                "EXPEDIENTE_COMPROBANTE",
                "ASIGNADO",
                "",
                str(io_numero),
                lcv_id,
                f"{io_numero}-2026",
                "4",
                "10",
            ]
        )

    contador = 0
    for indice, entrada in enumerate(plan[:4]):
        especial = detalles_plan[indice]
        _agregar(entrada, especial, f"lcv-{indice}", especial["io"])
    for indice, entrada in enumerate(plan[4:]):
        for detalle_plan in por_rh[indice]:
            contador += 1
            _agregar(entrada, detalle_plan, f"lcv-g{contador}", detalle_plan["io"])

    # Descuentos por RH que cuadran con el total confirmado. El RH de Carrasco
    # (indice 3) lleva el descuento real de la corrida.
    descuentos = [Decimal("883.00")] * 55
    descuentos[3] = Decimal("855.36")
    descuentos[54] = Decimal("878.51")
    assert sum(descuentos) == DESCUENTO_TOTAL

    for indice, recibo in enumerate(recibos):
        monto = sum(
            (d.sub_total for d in detalles if str(d.recibo_mensual_id) == recibo.id),
            Decimal("0.00"),
        )
        recibo.sub_total = monto
        recibo.descuento = descuentos[indice]
        recibo.honorarios = monto - descuentos[indice]

    assert sum((r.sub_total for r in recibos), Decimal(0)) == MONTO_TOTAL
    assert sum((r.honorarios for r in recibos), Decimal(0)) == HONORARIOS_TOTAL

    if corruptas:
        # Se pierde un RH: el invariante de conteo debe romperse.
        recibos = recibos[:-1]
        recibos[-1].sub_total = Decimal("0.00")
        recibos[-1].descuento = Decimal("0.00")
        recibos[-1].honorarios = Decimal("0.00")

    pagos_apertura = [
        _pago(f"apertura-{i}", f"lcv-ap{i}", None, 16 if i < 5 else 15)
        for i in range(253)
    ]
    pagos_apertura.extend(
        _pago(f"apertura-confirmada-{i}", f"lcv-confirmada-{i}", None, visitas)
        for i, visitas in enumerate((18, 2, 5, 9, 11, 2, 4, 3, 1))
    )

    return {
        "recibos": recibos,
        "detalles": detalles,
        "pagos_con_recibo": pagos,
        "pagos_apertura": pagos_apertura,
        "pagos_por_detalle": pagos_por_detalle,
        "comprobantes_por_general": {
            d.liquidacion_por_categoria_visitas.liquidacion_general.id: [
                SimpleNamespace(serie="F01", numero="00000001")
            ]
            for d in detalles
        },
        "operatividades": operatividades,
        "multiinspector_lista": [],
        "pagos_duplicados_lista": [],
        "total_rh": len(recibos),
        "rh_en_periodo": list(recibos),
        "rh_fuera_periodo": [],
        "total_detalles": len(detalles),
        "total_pagos_con_recibo": len(pagos),
        "visitas_facturadas": sum(p.inspecciones_pagadas for p in pagos),
        "visitas_detalle": sum(d.inspecciones_liquidadas for d in detalles),
        "bruto_total": sum((r.sub_total for r in recibos), Decimal(0)),
        "descuento_total": sum((r.descuento for r in recibos), Decimal(0)),
        "honorarios_total": sum((r.honorarios for r in recibos), Decimal(0)),
        "saldos_apertura_registros": len(pagos_apertura),
        "saldos_apertura_visitas": sum(p.inspecciones_pagadas for p in pagos_apertura),
        "multiinspector_io": 0,
        "inspector_operacion_total": 313,
        "pagos_duplicados": 0,
        "inspectores_distintos": len({r.inspector.id for r in recibos}),
        "cip_distintos": len({r.inspector.perfil_ingeniero.cip for r in recibos}),
        "_equivalencia_asignado": equivalencia_asignado,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Artefactos de la corrida
# ─────────────────────────────────────────────────────────────────────────────


def _filas_pendientes() -> list[list[str]]:
    """131 filas no importadas, todas con 0 visitas del mes."""
    motivos_no_match = [
        "Fila de relleno del Excel: no contiene datos de una liquidacion real.",
        "El comprobante coincide pero la liquidacion es de otra obra (N° 6560 es de 'X S.A.C.').",
        "El expediente SI existe en la base, pero con otros datos: el propietario, el distrito o las inspecciones programadas del Excel no coinciden con los registrados.",
        "No existe en la base: ni el expediente ni el propietario + distrito aparecen en ninguna liquidacion IO.",
    ]
    plan: list[tuple[str, str]] = []
    for indice in range(121):
        plan.append(("NO_MATCH_COMPROBANTE", motivos_no_match[indice % len(motivos_no_match)]))
    for _ in range(8):
        plan.append(
            (
                "DUPLICATE_IO",
                "La liquidacion IO ya fue asignada a otra fila de este libro: el Excel reutilizo el mismo comprobante para dos obras distintas.",
            )
        )
    plan.append(
        (
            "AMBIGUOUS_COMPROBANTE",
            "Hay 2 liquidaciones IO posibles y ninguna coincide con los datos del Excel: no se puede decidir cual es.",
        )
    )
    plan.append(
        (
            "AMBIGUOUS_COMPOSITE",
            "Hay 2 liquidaciones IO posibles y ninguna coincide con los datos del Excel: no se puede decidir cual es.",
        )
    )

    filas: list[list[str]] = []
    for indice, (estado, motivo) in enumerate(plan, start=1):
        filas.append(
            [
                "Libro Pendiente.xlsx",
                "069692",
                "2026",
                "11",
                str(100 + indice),
                f"{900000 + indice}-2026",
                f"F09-{indice:08d}",
                "ACME S.A.C.",
                "LIMA",
                "5",
                "0",
                "0",
                "",
                estado,
                motivo,
                "",
                "",
                "",
                "",
                "",
            ]
        )
    assert len(filas) == 131
    return filas


def _escribir_csv(path: Path, cabecera: list[str], filas: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(cabecera)
        writer.writerows(filas)


def _manifiesto(receipts: int) -> dict:
    base = connection.settings_dict
    payload = {
        "backup": {
            "details": [{} for _ in range(receipts)],
            "liquidacion_inspector_markers": [],
            "opening_payments": [],
            "receipt_payments": [],
            "receipts": [{} for _ in range(receipts)],
        },
        "database": {
            "host": str(base.get("HOST", "")),
            "name": str(base.get("NAME", "")),
            "port": str(base.get("PORT", "")),
        },
        "expected_counts": {"receipts": receipts},
        "scope": {
            "created_from_inclusive": "2026-12-14T00:00:00+00:00",
            "created_to_exclusive": "2026-12-14T01:00:00+00:00",
        },
        "schema_version": 1,
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return {
        **payload,
        "scope_sha256": hashlib.sha256(canonical).hexdigest(),
        "generated_at": "2026-12-14T01:00:00+00:00",
    }


@pytest.fixture()
def artefactos(tmp_path: Path, db_simulada) -> Path:
    """Artefactos coherentes con los invariantes confirmados."""
    estado = db_simulada()
    plan = _plan_rh()

    equivalencia = list(estado["_equivalencia_asignado"])    # 2957 lineas ASIGNADO sin visitas del mes (historicas / no facturables).
    for indice in range(2957):
        libro = plan[indice % len(plan)]["libro"]
        equivalencia.append(
            [
                libro,
                plan[indice % len(plan)]["cip"],
                "2026",
                "11",
                str(500 + indice),
                f"{700000 + indice}-2026",
                f"F08-{indice:08d}",
                "ACME S.A.C.",
                "LIMA",
                "10",
                "0",
                "0",
                "EXPEDIENTE_COMPROBANTE",
                "ASIGNADO",
                "",
                str(2000 + indice),
                f"lcv-h{indice}",
                f"{700000 + indice}-2026",
                "4",
                "10",
            ]
        )
    pendientes = _filas_pendientes()
    equivalencia.extend(pendientes)
    assert len(equivalencia) == 3448

    _escribir_csv(tmp_path / ARCHIVO_EQUIVALENCIA, CABECERA_EQUIVALENCIA, equivalencia)
    _escribir_csv(tmp_path / ARCHIVO_PENDIENTES, CABECERA_EQUIVALENCIA, pendientes)

    libros = sorted({entrada["libro"] for entrada in plan})
    _escribir_csv(
        tmp_path / ARCHIVO_FINAL,
        ["WORKBOOK", "CIP", "YEAR", "MONTH", "SOURCE_ROW", "STATUS", "DETAIL"],
        [[libro, "069692", "2026", "11", "", "IMPORTED", "monthly rows"] for libro in libros]
        + [
            [f"Libro Antiguo {i}.xlsx", "012345", "2026", "10", "", "SKIPPED_PERIOD", "fuera de --period"]
            for i in range(23)
        ]
        + [[f[0], f[1], "2026", "11", f[4], f[13], "X | Y"] for f in pendientes],
    )
    _escribir_csv(
        tmp_path / ARCHIVO_IDEMPOTENCIA,
        ["WORKBOOK", "CIP", "YEAR", "MONTH", "SOURCE_ROW", "STATUS", "DETAIL"],
        [[libro, "069692", "2026", "11", "", "YA_IMPORTADO", "recibo existente"] for libro in libros]
        + [
            [f"Libro Antiguo {i}.xlsx", "012345", "2026", "10", "", "SKIPPED_PERIOD", "fuera de --period"]
            for i in range(23)
        ]
        + [[f[0], f[1], "2026", "11", f[4], f[13], "X | Y"] for f in pendientes],
    )
    (tmp_path / ARCHIVO_MANIFIESTO_ORIGINAL).write_text(
        json.dumps(_manifiesto(78)), encoding="utf-8"
    )
    (tmp_path / ARCHIVO_MANIFIESTO_PARCIAL).write_text(
        json.dumps(_manifiesto(46)), encoding="utf-8"
    )
    return tmp_path


@pytest.fixture()
def db_simulada(monkeypatch):
    """Reemplaza la lectura de base por un estado sintetico controlable."""
    estado_holder: dict = {}

    def _instalar(corruptas: bool = False):
        estado = _estado_db(corruptas=corruptas)
        # Filas de equivalencia generadas junto con el estado (para el fixture).
        equivalencia: list[list[str]] = []
        monkeypatch.setattr(AuditCommand, "_leer_db", lambda self, periodo: estado)
        estado_holder["estado"] = estado
        estado_holder["equivalencia"] = equivalencia
        return estado

    return _instalar


# ─────────────────────────────────────────────────────────────────────────────
# Clasificacion de filas no importadas
# ─────────────────────────────────────────────────────────────────────────────


def test_fila_de_relleno_se_clasifica_como_amarillo():
    clasificacion, color = _clasificar_pendiente(
        "NO_MATCH_COMPROBANTE", "Fila de relleno del Excel: no contiene datos de una liquidacion real."
    )
    assert clasificacion == CLASIFICACION_RELLENO
    assert color == "amarillo"


def test_fila_sin_match_historica_se_clasifica_como_amarillo():
    clasificacion, color = _clasificar_pendiente(
        "NO_MATCH_COMPROBANTE",
        "No existe en la base: ni el expediente ni el propietario + distrito aparecen en ninguna liquidacion IO.",
    )
    assert clasificacion == CLASIFICACION_HISTORICA
    assert color == "amarillo"


def test_comprobante_reutilizado_es_incidencia_real():
    clasificacion, color = _clasificar_pendiente(
        "DUPLICATE_IO", "La liquidacion IO ya fue asignada a otra fila de este libro."
    )
    assert clasificacion == CLASIFICACION_COMPROBANTE_REUTILIZADO
    assert color == "rojo"


def test_ambiguedad_es_incidencia_real():
    clasificacion, color = _clasificar_pendiente(
        "AMBIGUOUS_COMPROBANTE", "Hay 2 liquidaciones IO posibles y ninguna coincide."
    )
    assert clasificacion == CLASIFICACION_AMBIGUEDAD
    assert color == "rojo"


def test_datos_inconsistentes_con_la_base_son_incidencia_real():
    clasificacion, color = _clasificar_pendiente(
        "NO_MATCH_COMPROBANTE",
        "El expediente SI existe en la base, pero con otros datos: el propietario, el distrito o las inspecciones programadas no coinciden.",
    )
    assert clasificacion == CLASIFICACION_DATOS_INCONSISTENTES
    assert color == "rojo"


def test_comprobante_de_otra_obra_es_incidencia_real():
    clasificacion, color = _clasificar_pendiente(
        "NO_MATCH_COMPROBANTE",
        "El comprobante coincide pero la liquidacion es de otra obra (N° 6560 es de 'X S.A.C.').",
    )
    assert clasificacion == CLASIFICACION_COMPROBANTE_ENTRE_OBRAS
    assert color == "rojo"


# ─────────────────────────────────────────────────────────────────────────────
# Manifiestos
# ─────────────────────────────────────────────────────────────────────────────


def test_sha256_de_manifiesto_detecta_manipulacion():
    manifiesto = _manifiesto(78)
    assert _sha256_manifiesto(manifiesto) == manifiesto["scope_sha256"]
    manifiesto["expected_counts"]["receipts"] = 999
    assert _sha256_manifiesto(manifiesto) != manifiesto["scope_sha256"]


# ─────────────────────────────────────────────────────────────────────────────
# Generacion del Excel
# ─────────────────────────────────────────────────────────────────────────────


def test_comando_genera_excel_con_hojas_filas_y_formatos(artefactos, db_simulada, tmp_path):
    db_simulada()
    salida = tmp_path / "auditoria.xlsx"

    call_command(
        "audit_rh_inspector_import",
        source_dir=str(artefactos),
        output=str(salida),
        stdout=None,
    )

    assert salida.exists()
    libro = load_workbook(salida)
    assert libro.sheetnames == HOJAS_ESPERADAS

    # Filas de datos por hoja (la ultima fila de las hojas tabulares es TOTAL).
    assert libro["RH Importados"].max_row == 57  # 55 datos + encabezado + TOTAL
    assert libro["Visitas Importadas"].max_row == 362  # 360 + encabezado + TOTAL
    assert libro["No Importado"].max_row == 133  # 131 + encabezado + TOTAL
    saldos_futuros = libro["Saldos Futuros"]
    assert saldos_futuros.max_row == 102  # 100 + encabezado + TOTAL
    assert saldos_futuros["I102"].value == "=SUM(I2:I101)"
    assert saldos_futuros["K102"].value == (
        "Saldo referencial; no representa visitas pendientes de cobro en noviembre."
    )
    assert libro["Correspondencia"].max_row == 3449  # 3448 + encabezado
    assert libro["Manifiestos"].max_row == 9  # 2 manifiestos + 6 artefactos + encabezado

    # Autofiltro y paneles congelados en las hojas tabulares.
    for titulo in HOJAS_ESPERADAS[1:8]:
        hoja = libro[titulo]
        assert hoja.freeze_panes == "A2", titulo
        assert hoja.auto_filter.ref, titulo

    # Sin celdas de error y con formulas vivas.
    formulas = 0
    for hoja in libro.worksheets:
        for fila in hoja.iter_rows():
            for celda in fila:
                assert celda.data_type != "e", (hoja.title, celda.coordinate)
                if celda.data_type == "f":
                    formulas += 1
    assert formulas > 0


def test_comando_aproba_un_estado_que_cumple_todos_los_invariantes(artefactos, db_simulada, tmp_path):
    db_simulada()
    salida = tmp_path / "auditoria_aprobada.xlsx"

    call_command(
        "audit_rh_inspector_import",
        source_dir=str(artefactos),
        output=str(salida),
        stdout=None,
    )

    libro = load_workbook(salida)
    assert libro["Resumen"]["B5"].value == "APROBADO"
    validaciones = libro["Validaciones"]
    fallos = [
        (validaciones.cell(fila, 3).value, validaciones.cell(fila, 4).value, validaciones.cell(fila, 5).value)
        for fila in range(2, validaciones.max_row + 1)
        if validaciones.cell(fila, 6).value == "FAIL"
    ]
    assert not fallos, fallos


def test_comando_falla_si_un_invariante_no_se_cumple(artefactos, db_simulada, tmp_path):
    db_simulada(corruptas=True)
    salida = tmp_path / "auditoria_rota.xlsx"

    with pytest.raises(CommandError) as error:
        call_command(
            "audit_rh_inspector_import",
            source_dir=str(artefactos),
            output=str(salida),
            stdout=None,
        )

    assert "invariante" in str(error.value).lower()
    # La evidencia del fallo queda en disco.
    assert salida.exists()
    libro = load_workbook(salida)
    assert libro["Resumen"]["B5"].value == "OBSERVADO"
    resultados = [
        libro["Validaciones"].cell(fila, 6).value
        for fila in range(2, libro["Validaciones"].max_row + 1)
    ]
    assert "FAIL" in resultados


def test_comando_con_flag_continua_aunque_haya_invariantes_fallidos(artefactos, db_simulada, tmp_path):
    db_simulada(corruptas=True)
    salida = tmp_path / "auditoria_observada.xlsx"

    call_command(
        "audit_rh_inspector_import",
        source_dir=str(artefactos),
        output=str(salida),
        allow_invariant_failures=True,
        stdout=None,
    )

    assert salida.exists()
    libro = load_workbook(salida)
    assert libro["Resumen"]["B5"].value == "OBSERVADO"


def test_comando_falla_si_faltan_artefactos(tmp_path):
    with pytest.raises(CommandError) as error:
        call_command(
            "audit_rh_inspector_import",
            source_dir=str(tmp_path / "vacio"),
            output=str(tmp_path / "salida.xlsx"),
            stdout=None,
        )
    assert "Faltan artefactos" in str(error.value)


# ─────────────────────────────────────────────────────────────────────────────
# Garantia READ-ONLY
# ─────────────────────────────────────────────────────────────────────────────


def test_comando_no_contiene_operaciones_de_escritura_en_la_base():
    """Guarda de regresion: la auditoria no puede escribir en la base."""
    fuente = Path(__file__).parents[2] / "management" / "commands" / "audit_rh_inspector_import.py"
    texto = fuente.read_text(encoding="utf-8")

    for prohibido in ("objects.create(", "objects.update_or_create(", ".bulk_create(", ".delete()"):
        assert prohibido not in texto, f"la auditoria no debe usar {prohibido}"
    # El unico ``.save(`` permitido es el del Workbook de openpyxl.
    assert texto.count(".save(") == 1
    assert "libro.save(output)" in texto


def test_comando_declara_la_transaccion_como_read_only():
    fuente = Path(__file__).parents[2] / "management" / "commands" / "audit_rh_inspector_import.py"
    texto = fuente.read_text(encoding="utf-8")
    assert "SET TRANSACTION READ ONLY" in texto
