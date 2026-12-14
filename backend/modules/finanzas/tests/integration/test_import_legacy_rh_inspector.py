"""Pruebas focalizadas del comando ``import_legacy_rh_inspector``.

Cubre las decisiones de la migración de RH de inspectores:

- Detección de plantilla tolerante (``EXPEDIENTE`` / ``EXPEDIENTES``).
- Detección de periodo con el año pegado al mes (``SETIEMBRE2026``).
- Normalización de texto para el emparejamiento por clave compuesta.
- Regla uno-a-uno: una misma IO no se puede asignar dos veces en un libro.
- Especialidad de revisión resuelta por capítulo, con respaldo genérico.
- El vínculo IO ↔ inspector se crea **sin operatividad** (política aplicada).
- El modo dry-run no escribe nada en la base.
"""
from datetime import date
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from openpyxl import Workbook

from modules.entidades.domain.models.municipalidad import Municipalidad
from modules.entidades.domain.models.ubigeo import (
    UbigeoDepartamento,
    UbigeoDistrito,
    UbigeoProvincia,
)
from modules.finanzas.management.commands.import_legacy_rh_inspector import (
    Command as ImportCommand,
    _composite_key,
    _composite_matches,
    _especialidad_por_capitulo,
    _expediente_compatible,
    _expediente_mismo,
    _match_comprobante,
    _ensure_billed_inspector_ios,
    _ensure_inspector_io,
    _headers,
    _match_expediente,
    _match_text,
    _manual_override_for_row,
    _misma_obra,
    _period,
    _parse_period,
    _resolve_operativity_key,
    _saldo_por_liquidacion,
    _should_shift_to_alternate_liquidacion,
)
from modules.finanzas.domain.models.descuento_inspector import EscalaDescuentoInspector
from modules.finanzas.domain.models.detalle_honorario_inspector import (
    DetalleHonorarioInspector,
)
from modules.finanzas.domain.models.registro_pago_inspector import RegistroPagoInspector
from modules.finanzas.domain.models.recibo_honorario_inspector_mensual import (
    ReciboHonorarioInspectorMensual,
)
from modules.liquidaciones.domain.models.inspector import (
    Inspector,
    InspectorOperacion,
    LiquidacionInspector,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_general.liquidacion import (
    LiquidacionGeneral,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.liquidacion_tipo import (
    LiquidacionPorCategoriaVisitas,
)
from modules.liquidaciones.domain.models.proyecto import Proyecto
from modules.liquidaciones.domain.models.tipo_liquidacion import (
    TipoLiquidacion as TipoLiquidacionModel,
)
from modules.liquidaciones.domain.constants import TipoLiquidacion as TipoLiquidacionConst
from modules.usuarios.domain.models.perfil_ingeniero import (
    Capitulo,
    EspecialidadRevision,
    EspecialidadRevisionCapitulo,
    PerfilIngeniero,
)


# ─────────────────────────── Helpers de worksheet ───────────────────────────


def _build_sheet(headers, period_value="SETIEMBRE 2026"):
    """Builds a worksheet pair (formulas / values) with the expected layout."""
    workbook = Workbook()
    formula_ws = workbook.active
    formula_ws.cell(1, 4, "0=DIC 2024; 1=ENERO 2025")
    formula_ws.cell(1, 9, "DIGITAR N° DEL MES DEL AÑO")
    formula_ws.cell(1, 10, "=HLOOKUP($D$1,$A$1:$Z$1,1,FALSE)")
    for index, name in enumerate(headers, start=1):
        formula_ws.cell(7, index, name)
    values_workbook = Workbook()
    values_ws = values_workbook.active
    values_ws.cell(1, 10, period_value)
    for index, name in enumerate(headers, start=1):
        values_ws.cell(7, index, name)
    return formula_ws, values_ws


# ───────────────────────────── Detección de plantilla ────────────────────────


def test_headers_acepta_expediente_en_singular():
    formula_ws, values_ws = _build_sheet(["ITEM", "EXPEDIENTE", "INSPECCIONES DEL MES"])
    header_row, headers = _headers(values_ws)
    assert header_row == 7
    assert "EXPEDIENTE" in headers


def test_headers_acepta_expedientes_en_plural():
    """El libro de Peña Ruesta trae ``EXPEDIENTES`` y antes quedaba omitido."""
    formula_ws, values_ws = _build_sheet(["ITEM", "EXPEDIENTES", "INSPECCIONES DEL MES"])
    header_row, headers = _headers(values_ws)
    assert header_row == 7
    assert "EXPEDIENTES" in headers


def test_headers_ignora_hoja_sin_columnas_de_visitas():
    formula_ws, values_ws = _build_sheet(["ITEM", "EXPEDIENTE"])
    header_row, headers = _headers(values_ws)
    assert header_row is None


# ─────────────────────────── Detección de periodo ────────────────────────────


def test_period_con_espacio_entre_mes_y_anio():
    formula_ws, values_ws = _build_sheet(["ITEM", "EXPEDIENTE", "INSPECCIONES DEL MES"])
    assert _period(formula_ws, values_ws) == (2026, 9)


def test_period_con_anio_pegado_al_mes():
    """El libro de Martinez Sosa trae ``SETIEMBRE2026`` sin espacio."""
    formula_ws, values_ws = _build_sheet(
        ["ITEM", "EXPEDIENTE", "INSPECCIONES DEL MES"], period_value="SETIEMBRE2026"
    )
    assert _period(formula_ws, values_ws) == (2026, 9)


def test_period_devuelve_none_sin_hlookup():
    workbook = Workbook()
    formula_ws = workbook.active
    values_ws = Workbook().active
    assert _period(formula_ws, values_ws) is None


def test_parse_period_exige_formato_yyyy_mm():
    assert _parse_period("2026-11") == (2026, 11)
    with pytest.raises(CommandError, match="YYYY-MM"):
        _parse_period("11-2026")


def test_command_omite_workbook_fuera_del_periodo(db, tmp_path, monkeypatch):
    formula_ws, values_ws = _build_sheet(
        [
            "ITEM",
            "DISTRITO",
            "ADMINISTRADO",
            "EXPEDIENTE",
            "Nro. Comp.",
            "Importe Bruto",
            "N° Insp. Program.",
            "Costo por inspección",
            "INSPECCIONES DEL MES",
            "N° INSP. PAGADAS HASTA MES ANTERIOR",
        ],
        period_value="OCTUBRE 2026",
    )
    values_ws.cell(5, 3, "Inspector CIP 081225")
    source = tmp_path / "octubre.xlsx"
    source.write_bytes(b"workbook mocked by test")
    report = tmp_path / "report.csv"

    monkeypatch.setattr(
        "modules.finanzas.management.commands.import_legacy_rh_inspector.load_workbook",
        lambda _path, data_only: type(
            "WorkbookStub", (), {"active": values_ws if data_only else formula_ws}
        )(),
    )

    ImportCommand().handle(
        source=str(source),
        apply=False,
        report_path=str(report),
        limit=None,
        period="2026-11",
    )

    assert "SKIPPED_PERIOD" in report.read_text(encoding="utf-8-sig")


# ─────────────────────── Normalización y clave compuesta ────────────────────


def test_match_text_normaliza_acentos_mayusculas_y_espacios():
    assert _match_text("  Ingenieria  Civil ") == "INGENIERIA CIVIL"
    assert _match_text("Ingeniería Civil") == _match_text("INGENIERIA CIVIL")


@pytest.mark.parametrize(
    ("workbook", "cip", "expediente", "comprobante", "programadas", "visitas", "costo", "bruto", "io"),
    [
        (
            "Liquidacion Ing Mauricio Quiquia Orbal 2026.xlsx",
            "081225",
            "26593-2026",
            "B02-00129519 / B02-00130049",
            9,
            2,
            Decimal("484"),
            Decimal("4356"),
            38,
        ),
        (
            "Liquidacion Ing Mejia Azañero Jessica 2026.xlsx",
            "063986",
            "47330-2024",
            "F04-00051501",
            3,
            1,
            Decimal("484"),
            Decimal("1452"),
            10509,
        ),
        (
            "Liquidacion Ing Sulca Andres 2026.xlsx",
            "096404",
            "26865-2025",
            "F01-00039679",
            2,
            1,
            Decimal("231"),
            Decimal("462"),
            10749,
        ),
    ],
)
def test_overrides_manuales_exigen_la_firma_exacta(
    workbook, cip, expediente, comprobante, programadas, visitas, costo, bruto, io
):
    override = _manual_override_for_row(
        workbook,
        cip,
        expediente,
        comprobante,
        programadas,
        visitas,
        costo,
        bruto,
    )
    assert override["target_io_numero"] == io


def test_override_manual_aborta_si_la_fila_cambia():
    with pytest.raises(CommandError, match="Override manual invalido"):
        _manual_override_for_row(
            "Liquidacion Ing Sulca Andres 2026.xlsx",
            "096404",
            "26865-2025",
            "F01-00039679",
            2,
            2,
            Decimal("231"),
            Decimal("462"),
        )


def test_no_desplaza_una_liquidacion_ya_facturada_en_el_mismo_periodo():
    assert not _should_shift_to_alternate_liquidacion(0, 3, 3)
    assert _should_shift_to_alternate_liquidacion(0, 3, 0)
    assert not _should_shift_to_alternate_liquidacion(2, 3, 0)


def test_composite_key_usa_propietario_distrito_y_visitas():
    key = _composite_key("Propietario Sac", "San Borja", 4)
    assert key == ("PROPIETARIO SAC", "SAN BORJA", 4)


# ───────────────────── Expediente: el legacy escribe ceros de más ───────────


def test_match_expediente_ignora_ceros_a_la_izquierda():
    # el legacy escribio la misma obra de dos formas
    assert _match_expediente("E-00780-2024/24393") == _match_expediente(
        "E-00780-2024/024393"
    )
    assert _match_expediente("  e-00780-2024/24393 ") == _match_expediente(
        "E-00780-2024/024393"
    )


def test_match_expediente_distingue_obras_distintas():
    assert _match_expediente("2025-0035985") != _match_expediente("2025-0035986")
    assert _match_expediente("E-00780-2024/24393") != _match_expediente(
        "E-00780-2025/24393"
    )


def test_misma_obra_exige_expediente_comprobante_y_visitas():
    assert _misma_obra(
        "E-00780-2024/24393", "B04-00579758", 1,
        "E-00780-2024/024393", "B04-00579758", 1,
    )
    # mismo expediente, pero distintas visitas programadas: es otra obra
    assert not _misma_obra(
        "E-00780-2024/24393", "B04-00579758", 23,
        "E-00780-2024/24393", "B04-00579758", 1,
    )
    # mismo expediente y visitas, pero distinto comprobante: es otra obra
    assert not _misma_obra(
        "E-00780-2024/24393", "B04-00579758", 1,
        "E-00780-2024/24393", "B04-00592880", 1,
    )


def test_saldo_por_liquidacion_usa_el_excel_cuando_es_consistente():
    saldo, previas, nota = _saldo_por_liquidacion(6, 0, 5, 0)
    assert (saldo, previas) == (6, 0)
    assert nota == ""


def test_saldo_por_liquidacion_rechaza_si_no_alcanza():
    # 4 programadas, 3 ya pagadas (segun el Excel y segun el sistema) y se
    # piden 3 mas: no hay saldo con ninguna de las dos fuentes
    saldo, previas, nota = _saldo_por_liquidacion(4, 3, 3, 3)
    assert (saldo, previas) == (1, 3)
    assert nota == ""


def test_saldo_por_liquidacion_usa_el_sistema_si_la_fila_del_excel_es_imposible():
    # 4 programadas, el Excel dice 3 pagadas y pide 3 mas: 6 > 4, imposible
    saldo, previas, nota = _saldo_por_liquidacion(4, 3, 3, 0)
    assert (saldo, previas) == (4, 0)
    assert "imposible" in nota
    assert "0 visitas pagadas" in nota


# ───────────────── Comprobante y expediente: el legacy los escribe distinto ──


def test_match_comprobante_ignora_los_ceros_a_la_izquierda():
    # el Excel escribe B09-00006742 y la base lo tiene como B09-0006742
    assert _match_comprobante("B09", "00006742") == _match_comprobante("B09", "6742")
    assert _match_comprobante("b09", " 6742 ") == _match_comprobante("B09", "0006742")
    assert _match_comprobante("B09", "6742") != _match_comprobante("B09", "6743")


def test_expediente_mismo_tolera_el_ano_omitido_o_abreviado():
    assert _expediente_mismo("E012107011-21", "E012107011-2021")
    assert _expediente_mismo("6034", "6034-2024")
    assert _expediente_mismo("10196-23", "10196-2023")
    assert _expediente_mismo("4470", "4470-2020")
    assert _expediente_mismo("5681-2020", "E-5681-2020")
    assert _expediente_mismo("01706-I-2022", "01706-1-2022")


def test_expediente_mismo_no_confunde_obras_distintas():
    assert not _expediente_mismo("51745-2017", "51738-2017")
    assert not _expediente_mismo("E012223461-2022", "E012403354-2024")
    assert not _expediente_mismo("2024-03332", "NO TOCAR")


def test_expediente_compatible_acepta_expedientes_compuestos():
    assert _expediente_compatible(
        "3031-2018 / E012120501-2021", "E012120501-2021"
    )
    assert _expediente_compatible("E012107011-2021", "E012107011-21")
    assert not _expediente_compatible("51745-2017", "51738-2017")


class _FakeLcv:
    def __init__(self, identifier):
        self.id = identifier


def test_composite_matches_devuelve_el_unico_candidato():
    index = {_composite_key("Propietario Sac", "San Borja", 4): [_FakeLcv(1)]}
    matches = _composite_matches(index, "PROPIETARIO SAC", "SAN BORJA", 4, set())
    assert [item.id for item in matches] == [1]


def test_composite_matches_no_reutiliza_una_io_ya_usada():
    """Regla uno a uno: la misma IO no se asigna dos veces en el mismo libro."""
    index = {_composite_key("Propietario Sac", "San Borja", 4): [_FakeLcv(1)]}
    matches = _composite_matches(index, "PROPIETARIO SAC", "SAN BORJA", 4, {1})
    assert matches == []


def test_composite_matches_es_ambigua_con_dos_candidatos():
    index = {
        _composite_key("Propietario Sac", "San Borja", 4): [_FakeLcv(1), _FakeLcv(2)],
    }
    matches = _composite_matches(index, "PROPIETARIO SAC", "SAN BORJA", 4, set())
    assert len(matches) == 2


def test_composite_matches_ignora_datos_incompletos():
    index = {_composite_key("Propietario Sac", "San Borja", 4): [_FakeLcv(1)]}
    assert _composite_matches(index, "", "SAN BORJA", 4, set()) == []
    assert _composite_matches(index, "PROPIETARIO SAC", "", 4, set()) == []
    assert _composite_matches(index, "PROPIETARIO SAC", "SAN BORJA", 0, set()) == []


# ─────────────────────────────── Fixtures de BD ──────────────────────────────


@pytest.fixture
def ubigeo(db):
    depto = UbigeoDepartamento.objects.create(nombre="LIMA")
    prov = UbigeoProvincia.objects.create(departamento=depto, nombre="LIMA")
    return UbigeoDistrito.objects.create(provincia=prov, nombre="MIRAFLORES", ubigeo="150132")


@pytest.fixture
def municipalidad(db, ubigeo):
    return Municipalidad.objects.create(
        codigo="M001", nombre="Municipalidad de Miraflores", distrito=ubigeo
    )


@pytest.fixture
def tipo_io(db):
    return TipoLiquidacionModel.objects.get_or_create(
        codigo=TipoLiquidacionConst.INSPECCION_OBRA,
        defaults={"nombre": "Inspección de Obra"},
    )[0]


@pytest.fixture
def capitulo(db):
    return Capitulo.objects.create(
        registro_id="02", abreviacion="CIVIL", nombre="INGENIERIA CIVIL"
    )


@pytest.fixture
def especialidad_civil(db):
    return EspecialidadRevision.objects.create(slug="civil", nombre="Ingeniería Civil")


@pytest.fixture
def especialidad_generica(db):
    return EspecialidadRevision.objects.create(
        slug="inspeccion-obra", nombre="Inspección de Obra"
    )


@pytest.fixture
def mapeo_capitulo(db, capitulo, especialidad_civil):
    return EspecialidadRevisionCapitulo.objects.create(
        capitulo=capitulo, especialidad_revision=especialidad_civil
    )


@pytest.fixture
def perfil(db, capitulo):
    return PerfilIngeniero.objects.create(
        cip="076798",
        nombres="RONALD",
        apellido_paterno="AMORETTI",
        apellido_materno="SOTELO",
        capitulo=capitulo,
    )


@pytest.fixture
def inspector(db, perfil):
    return Inspector.objects.create(perfil_ingeniero=perfil)


@pytest.fixture
def liquidacion_io(db, municipalidad, tipo_io, ubigeo):
    proyecto = Proyecto.objects.create(
        nombre_propietario="Propietario IO SAC",
        direccion="Av. Test 123",
        distrito=ubigeo,
        entidad_tipo_documento="RUC",
        entidad_numero_documento="20456789012",
        entidad_razon_social="Propietario IO SAC",
    )
    general = LiquidacionGeneral.objects.create(
        proyecto=proyecto,
        municipalidad=municipalidad,
        tipo_liquidacion=tipo_io,
        expediente="EXP-RH-001",
        estado="REGISTRADO",
        sub_total=Decimal("1000.00"),
        total=Decimal("1180.00"),
    )
    return LiquidacionPorCategoriaVisitas.objects.create(
        liquidacion_general=general,
        cantidad_visitas=10,
        porcentaje_uit=Decimal("0.05"),
        categoria="3",
    )


# ───────────────────── Especialidad resuelta por capítulo ────────────────────


def test_especialidad_por_capitulo_resuelve_el_mapeo(db, perfil, mapeo_capitulo, especialidad_civil):
    especialidad, status = _especialidad_por_capitulo(perfil.capitulo_id)
    assert especialidad == especialidad_civil
    assert status is None


def test_especialidad_por_capitulo_sin_mapeo_usa_la_generica(db, perfil, especialidad_generica):
    """Sin mapeo se usa la especialidad genérica y se reporta la inconsistencia."""
    especialidad, status = _especialidad_por_capitulo(perfil.capitulo_id)
    assert especialidad == especialidad_generica
    assert status == "CAPITULO_SIN_MAPEO"


def test_especialidad_por_capitulo_sin_capitulo(db):
    especialidad, status = _especialidad_por_capitulo(None)
    assert especialidad is None
    assert status == "SIN_CAPITULO"


# ───────────────── Política de operatividad: el vínculo va en NULL ────────────


def test_ensure_inspector_io_crea_el_vinculo_sin_operatividad(
    db, inspector, liquidacion_io, perfil, mapeo_capitulo, especialidad_civil
):
    """La migración NO crea operatividades: el vínculo queda con operatividad nula."""
    resultado, status = _ensure_inspector_io("076798", liquidacion_io, apply=True)
    assert resultado == inspector
    vinculo = LiquidacionInspector.objects.get(
        liquidacion=liquidacion_io, inspector=inspector
    )
    assert vinculo.inspector_operacion_id is None
    assert vinculo.especialidad_revision == especialidad_civil
    assert InspectorOperacion.objects.filter(inspector=inspector).count() == 0


def test_ensure_inspector_io_no_toca_los_vinculos_existentes(
    db, inspector, liquidacion_io, perfil, mapeo_capitulo, especialidad_civil, tipo_io
):
    """Si el vínculo ya existe, no se modifica (idempotencia)."""
    operacion = InspectorOperacion.objects.create(
        inspector=inspector,
        tipo_liquidacion=tipo_io,
        categoria="3",
        especialidad_revision=especialidad_civil,
    )
    LiquidacionInspector.objects.create(
        liquidacion=liquidacion_io,
        inspector=inspector,
        inspector_operacion=operacion,
        especialidad_revision=especialidad_civil,
    )
    _ensure_inspector_io("076798", liquidacion_io, apply=True)
    vinculo = LiquidacionInspector.objects.get(
        liquidacion=liquidacion_io, inspector=inspector
    )
    assert vinculo.inspector_operacion_id == operacion.id
    assert InspectorOperacion.objects.filter(inspector=inspector).count() == 1


def test_ensure_inspector_io_no_agrega_un_segundo_inspector(
    db, inspector, liquidacion_io, perfil, mapeo_capitulo, especialidad_civil, tipo_io
):
    legacy_perfil = PerfilIngeniero.objects.create(
        cip="999999",
        nombres="INSPECTOR",
        apellido_paterno="LEGACY",
        apellido_materno="IO",
        capitulo=perfil.capitulo,
    )
    legacy_inspector = Inspector.objects.create(perfil_ingeniero=legacy_perfil)
    legacy_operacion = InspectorOperacion.objects.create(
        inspector=legacy_inspector,
        tipo_liquidacion=tipo_io,
        categoria="3",
        especialidad_revision=especialidad_civil,
    )
    legacy_link = LiquidacionInspector.objects.create(
        liquidacion=liquidacion_io,
        inspector=legacy_inspector,
        inspector_operacion=legacy_operacion,
        especialidad_revision=especialidad_civil,
    )

    resultado, _ = _ensure_inspector_io("076798", liquidacion_io, apply=True)

    assert resultado == inspector
    assert list(LiquidacionInspector.objects.filter(liquidacion=liquidacion_io)) == [
        legacy_link
    ]
    assert InspectorOperacion.objects.count() == 1


def test_fila_sin_visitas_no_crea_asignacion_de_inspector(
    db, liquidacion_io, perfil, mapeo_capitulo
):
    inspector, status = _ensure_billed_inspector_ios(
        "076798",
        [(10, liquidacion_io, 4, 0)],
    )

    assert inspector is None
    assert status == "NO_MONTHLY_VISITS"
    assert not LiquidacionInspector.objects.filter(liquidacion=liquidacion_io).exists()


def test_resolve_operativity_key_sin_operatividad_para_vinculo_nuevo(
    db, inspector, liquidacion_io, perfil, mapeo_capitulo
):
    assert _resolve_operativity_key(inspector, liquidacion_io) == "SIN_OPERATIVIDAD"


def test_resolve_operativity_key_devuelve_la_operatividad_del_vinculo(
    db, inspector, liquidacion_io, perfil, mapeo_capitulo, especialidad_civil, tipo_io
):
    operacion = InspectorOperacion.objects.create(
        inspector=inspector,
        tipo_liquidacion=tipo_io,
        categoria="3",
        especialidad_revision=especialidad_civil,
    )
    LiquidacionInspector.objects.create(
        liquidacion=liquidacion_io,
        inspector=inspector,
        inspector_operacion=operacion,
        especialidad_revision=especialidad_civil,
    )
    assert _resolve_operativity_key(inspector, liquidacion_io) == str(operacion.id)


# ────────────── Expediente: el comando NO debe tocarlo ────────────────────────


def test_items_anidados_desde_dict_no_marcan_expediente_como_enviado():
    """Al anidar dicts, ``expediente`` queda ausente y el flujo no lo toca.

    Si se pasara una instancia del schema, Pydantic la reconstruye al
    anidarla y marca TODOS sus campos como enviados: ``expediente`` vacio
    significa "limpiar" y borra el expediente de la liquidacion.
    """
    from modules.finanzas.domain.schemas import (
        RHInspectorCotizarIn,
        RHInspectorCotizarItemIn,
    )

    item = RHInspectorCotizarItemIn(
        liquidacion_categoria_visitas_id="abc", cantidad_visitas=2
    )
    payload_instancia = RHInspectorCotizarIn(
        cip="023555", periodo=2026, mes=10, items=[item]
    )
    payload_dict = RHInspectorCotizarIn(
        cip="023555",
        periodo=2026,
        mes=10,
        items=[{"liquidacion_categoria_visitas_id": "abc", "cantidad_visitas": 2}],
    )
    assert "expediente" not in payload_dict.items[0].model_fields_set
    assert "expediente" in payload_instancia.items[0].model_fields_set


def test_cleanup_run_backup_apply_e_idempotencia(
    db,
    tmp_path,
    monkeypatch,
    inspector,
    liquidacion_io,
    especialidad_civil,
):
    from modules.finanzas.management.commands import cleanup_legacy_rh_inspector_run

    scale = EscalaDescuentoInspector.objects.create(
        nombre="Test",
        periodo_inicio=date(2020, 1, 1),
    )
    link = LiquidacionInspector.objects.create(
        liquidacion=liquidacion_io,
        inspector=inspector,
        especialidad_revision=especialidad_civil,
        periodo=2026,
        mes=11,
    )
    receipt = ReciboHonorarioInspectorMensual.objects.create(
        inspector=inspector,
        periodo=2026,
        mes=11,
        escala_descuento=scale,
        sub_total=Decimal("200.00"),
        descuento=Decimal("30.00"),
        honorarios=Decimal("170.00"),
        tasa_descuento=Decimal("0.15"),
    )
    detail = DetalleHonorarioInspector.objects.create(
        recibo_mensual=receipt,
        liquidacion_por_categoria_visitas=liquidacion_io,
        inspecciones_liquidadas=2,
        costo_por_inspeccion=Decimal("100.00"),
        monto_contribuido=Decimal("200.00"),
        importe_bruto=Decimal("1000.00"),
    )
    receipt_payment = RegistroPagoInspector.objects.create(
        liquidacion_por_categoria_visitas=liquidacion_io,
        periodo=2026,
        mes=11,
        inspecciones_pagadas=2,
        fecha_registro=date(2026, 11, 1),
        recibo_mensual=receipt,
    )
    opening_payment = RegistroPagoInspector.objects.create(
        liquidacion_por_categoria_visitas=liquidacion_io,
        periodo=2026,
        mes=1,
        inspecciones_pagadas=3,
        fecha_registro=date(2026, 1, 1),
        recibo_mensual=None,
    )
    expected = {
        "receipts": 1,
        "details": 1,
        "receipt_payments": 1,
        "receipt_visits": 2,
        "opening_payments": 1,
        "opening_visits": 3,
    }
    monkeypatch.setattr(cleanup_legacy_rh_inspector_run, "EXPECTED_COUNTS", expected)
    manifest = tmp_path / "manifest.json"
    common_args = [
        "--manifest-path",
        str(manifest),
        "--created-from",
        "2020-01-01T00:00:00Z",
        "--created-to",
        "2030-01-01T00:00:00Z",
    ]

    call_command("cleanup_legacy_rh_inspector_run", *common_args)
    assert manifest.exists()
    assert ReciboHonorarioInspectorMensual.objects.filter(id=receipt.id).exists()
    assert RegistroPagoInspector.objects.filter(id=opening_payment.id).exists()

    original_identity = (
        liquidacion_io.id,
        liquidacion_io.liquidacion_general.expediente,
        liquidacion_io.categoria,
    )
    operations_before = InspectorOperacion.objects.count()
    call_command("cleanup_legacy_rh_inspector_run", *common_args, "--apply")

    assert not ReciboHonorarioInspectorMensual.objects.filter(id=receipt.id).exists()
    assert not DetalleHonorarioInspector.objects.filter(id=detail.id).exists()
    assert not RegistroPagoInspector.objects.filter(id=receipt_payment.id).exists()
    assert not RegistroPagoInspector.objects.filter(id=opening_payment.id).exists()
    link.refresh_from_db()
    liquidacion_io.refresh_from_db()
    assert (link.periodo, link.mes) == (None, None)
    assert (
        liquidacion_io.id,
        liquidacion_io.liquidacion_general.expediente,
        liquidacion_io.categoria,
    ) == original_identity
    assert InspectorOperacion.objects.count() == operations_before

    output = StringIO()
    call_command(
        "cleanup_legacy_rh_inspector_run",
        *common_args,
        "--apply",
        stdout=output,
    )
    assert "already applied" in output.getvalue()
