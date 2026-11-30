"""
Integration tests del bloque `calculo` de las candidatas del RH Delegado.

Cubre el clasificador `CalculoEstadoCandidataService` y su cableado completo
(core service → orchestrator → presenter → schema HTTP).

Reglas que se verifican:
- La clasificación se deriva SOLO de snapshots persistidos (nunca de la
  tarifa vigente ni de la TasaDelegado).
- Precedencia: NO_VERIFICABLE > INCONSISTENTE > NORMAL.
- Tolerancia S/ 0.02 INCLUSIVA (una diferencia de 0.02 es NORMAL; recién
  por encima de 0.02 es INCONSISTENTE).
- La atribución del importe a la especialidad se deriva del PORCENTAJE
  persistido (nunca de un divisor constante tipo H = 3 ni del número de
  candidatas).
- El flag `legacy` NO es un atajo: una liquidación legacy se clasifica con
  el mismo clasificador y sólo es NO_VERIFICABLE si falta el dato persistido
  que hace falta para replayar la fórmula.
- La regla de H habilitadas (padre − Σ detalles == acumulación persistida).
- Replay de los fallbacks NULL de `get_importes_po_detalle`
  (importe_parcial → subtotal, ajuste_redondeo → 0.00).
- Sin N+1: el precargue mantiene constante el número de queries por página.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from modules.liquidaciones.domain.constants import (
    EstadoCalculoCandidata,
    EstrategiaCotizacionPO,
    ModoCalculoLiquidacion,
    MotivoCalculoCandidata,
)
from modules.liquidaciones.domain.models.delegado import (
    Delegado,
    DelegadoOperacion,
    DelegadoOperacionPeriodo,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_general.liquidacion import (
    LiquidacionGeneral,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.liquidacion_tipo import (
    LiquidacionPorcentajeObra,
    LiquidacionPorcentajeObraAcumulacion,
    LiquidacionPorcentajeObraDetalle,
    LiquidacionPorMetroCuadrado,
)
from modules.liquidaciones.domain.models.proyecto import Proyecto
from modules.liquidaciones.domain.services.core.delegado.calculo_estado_candidata_service import (
    CalculoEstadoCandidataService,
)
from modules.liquidaciones.domain.services.core.delegado.delegado_core_service import (
    DelegadoCoreService,
)
from modules.liquidaciones.domain.services.orchestrators.delegado_orchestrator import (
    DelegadoOrchestrator,
)
from modules.liquidaciones.presentation.presenters.delegado_presenter import DelegadoPresenter
from modules.usuarios.domain.models.perfil_ingeniero import PerfilIngeniero


# ── Constantes del escenario ──────────────────────────────────────────────────

VALOR_DECLARADO = Decimal("1000000.00")
PORCENTAJE_PO = Decimal("0.0010")
PORCENTAJE_HABILITADAS = Decimal("0.0030")  # H (3) × f (0.0010)
IGV = Decimal("0.18")
SUBTOTAL_PO = Decimal("1000.00")
TOTAL_PO = Decimal("1180.00")
CUOTA_HABILITADAS = Decimal("1000.00")
SUBTOTAL_HABILITADAS = Decimal("3000.00")
TOTAL_HABILITADAS = Decimal("3540.00")
ACUMULADO_HABILITADAS = Decimal("2000.00")
AREA_M2 = Decimal("100.00")
COSTO_M2 = Decimal("20.00")
TOTAL_M2 = Decimal("2000.00")
SUBTOTAL_M2 = Decimal("1694.92")


# ── Fixtures ───────────────────────────────────────────────────────────────────


@pytest.fixture
def core_service(db):
    return DelegadoCoreService()


@pytest.fixture
def orchestrator(db, core_service):
    return DelegadoOrchestrator(core_service=core_service)


@pytest.fixture
def presentador():
    return DelegadoPresenter()


@pytest.fixture
def calculo_service():
    return CalculoEstadoCandidataService()


def _crear_proyecto(indice: int, municipalidad, ubigeo_distrito) -> Proyecto:
    """Cada liquidación necesita su propio proyecto (OneToOne)."""
    from modules.entidades.domain.models import Entidad

    entidad = Entidad.objects.create(
        tipo_documento="RUC",
        numero_documento=f"2045678901{indice}",
    )
    return Proyecto.objects.create(
        entidad=entidad,
        nombre_propietario=f"Propietario {indice}",
        direccion=f"Av. Test {indice}",
        distrito_id=ubigeo_distrito.id,
        entidad_tipo_documento="RUC",
        entidad_numero_documento=f"2045678901{indice}",
        entidad_razon_social=f"Propietario {indice}",
    )


def _crear_liquidacion(
    proyecto,
    municipalidad,
    tipo_liquidacion,
    usuario,
    expediente,
    sub_total,
    total,
    igv_vigente,
    uit_vigente,
    modo_calculo=ModoCalculoLiquidacion.TARIFA,
    legacy=False,
):
    return LiquidacionGeneral.objects.create(
        proyecto=proyecto,
        municipalidad=municipalidad,
        tipo_liquidacion=tipo_liquidacion,
        usuario_creador=usuario,
        expediente=expediente,
        sub_total=sub_total,
        total=total,
        igv_id=igv_vigente,
        uit_id=uit_vigente,
        modo_calculo=modo_calculo,
        legacy=legacy,
    )


def _crear_po(
    lg,
    *,
    valor_declarado=VALOR_DECLARADO,
    porcentaje_liquidacion=PORCENTAJE_PO,
    estrategia=EstrategiaCotizacionPO.NORMAL_SELECCIONADAS,
    habilitadas=None,
    porcentaje_tarifa=PORCENTAJE_PO,
    tarifa_aplicada=None,
    derecho=None,
    porcentaje_minimo_uit=Decimal("0.10"),
    derecho_maximo=Decimal("50000.00"),
):
    """Crea el PO padre con los snapshots que el motor persiste."""
    from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.tarifas_reglas import (
        DerechoPorcentajeObra,
    )

    if derecho is None:
        derecho = DerechoPorcentajeObra.objects.create(
            derecho_minimo=Decimal("500.00"),
            derecho_maximo=derecho_maximo,
            porcentaje_minimo_uit=porcentaje_minimo_uit,
            periodo_inicio=date(2024, 1, 1),
            periodo_fin=None,
        )
    return LiquidacionPorcentajeObra.objects.create(
        liquidacion_general=lg,
        valor_declarado=valor_declarado,
        porcentaje_liquidacion=porcentaje_liquidacion,
        estrategia_cotizacion=estrategia,
        cantidad_especialidades_habilitadas=habilitadas,
        porcentaje_tarifa=porcentaje_tarifa,
        tarifa_aplicada=tarifa_aplicada,
        derecho_minimo=Decimal("607.70"),
        derecho_maximo=derecho_maximo,
        porcentaje_minimo_uit=porcentaje_minimo_uit,
        derecho_aplicado=derecho,
    )


def _crear_detalle(
    po,
    especialidad,
    *,
    porcentaje_aplicado=PORCENTAJE_PO,
    subtotal=SUBTOTAL_PO,
    importe_parcial=SUBTOTAL_PO,
    ajuste_redondeo=Decimal("0.00"),
    tarifa_aplicada=None,
):
    return LiquidacionPorcentajeObraDetalle.objects.create(
        liquidacion_porcentaje=po,
        tarifa_aplicada=tarifa_aplicada,
        especialidad=especialidad,
        porcentaje_aplicado=porcentaje_aplicado,
        subtotal=subtotal,
        importe_parcial=importe_parcial,
        ajuste_redondeo=ajuste_redondeo,
    )


@pytest.fixture
def po_consistente(
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """Liquidación PO NORMAL_SELECCIONADAS 100% coherente con sus snapshots."""
    proyecto = _crear_proyecto(1, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_edificacion, create_user,
        "EXP-PO-OK", SUBTOTAL_PO, TOTAL_PO, igv_vigente, uit_vigente,
    )
    po = _crear_po(lg, tarifa_aplicada=tarifa_porcentaje_obra_estructuras)
    detalle = _crear_detalle(
        po, especialidad_estructuras,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    return lg, po, detalle


@pytest.fixture
def po_habilitadas(
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """PO TARIFA_HABILITADAS_PARTICIPANTES con H=3 y un solo participante.

    Por diseño, Σ detalles (1000.00) < padre (3000.00): la diferencia vive en
    la fila de acumulación.
    """
    proyecto = _crear_proyecto(2, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_edificacion, create_user,
        "EXP-PO-H3", SUBTOTAL_HABILITADAS, TOTAL_HABILITADAS, igv_vigente, uit_vigente,
    )
    po = _crear_po(
        lg,
        porcentaje_liquidacion=PORCENTAJE_HABILITADAS,
        estrategia=EstrategiaCotizacionPO.TARIFA_HABILITADAS_PARTICIPANTES,
        habilitadas=3,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    detalle = _crear_detalle(
        po, especialidad_estructuras,
        subtotal=CUOTA_HABILITADAS,
        importe_parcial=CUOTA_HABILITADAS,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    return lg, po, detalle


@pytest.fixture
def m2_consistente(
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_habilitacion_urbana,
    tarifa_m2_hu,
    derecho_m2_vigente,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """Liquidación M2 coherente: total = área × costo_por_m2."""
    proyecto = _crear_proyecto(3, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_habilitacion_urbana, create_user,
        "EXP-M2-OK", SUBTOTAL_M2, TOTAL_M2, igv_vigente, uit_vigente,
    )
    lm2 = LiquidacionPorMetroCuadrado.objects.create(
        liquidacion_general=lg,
        area_m2=AREA_M2,
        costo_por_m2=COSTO_M2,
        derecho_minimo=derecho_m2_vigente.derecho_minimo,
        derecho_maximo=derecho_m2_vigente.derecho_maximo,
        tarifa_aplicada=tarifa_m2_hu,
        derecho=derecho_m2_vigente,
    )
    return lg, lm2


# ── Clasificador: estado NORMAL ───────────────────────────────────────────────


@pytest.mark.django_db
def test_po_coherente_se_clasifica_como_normal(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación PO cuyos snapshots son coherentes entre sí
    WHEN se clasifica la candidata
    THEN el estado es NORMAL con motivo OK y sin diferencias.
    """
    lg, _po, _detalle = po_consistente

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK
    assert resultado.diferencias == []
    assert resultado.estrategia_cotizacion == EstrategiaCotizacionPO.NORMAL_SELECCIONADAS


@pytest.mark.django_db
def test_po_habilitadas_con_acumulacion_se_clasifica_como_normal(
    calculo_service,
    po_habilitadas,
    especialidad_estructuras,
):
    """
    GIVEN un PO TARIFA_HABILITADAS_PARTICIPANTES con H=3, 1 participante y la
    fila de acumulación persistida con la diferencia padre − Σ detalles
    WHEN se clasifica la candidata
    THEN el estado es NORMAL (la diferencia NO es una inconsistencia).
    """
    lg, po, _detalle = po_habilitadas
    LiquidacionPorcentajeObraAcumulacion.objects.create(
        liquidacion_porcentaje=po,
        porcentaje_acumulado=Decimal("0.0020"),
        subtotal_acumulado=ACUMULADO_HABILITADAS,
    )

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK


@pytest.mark.django_db
def test_m2_coherente_se_clasifica_como_normal(
    calculo_service,
    m2_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación M2 con total = área × costo_por_m2
    WHEN se clasifica la candidata
    THEN el estado es NORMAL y la estrategia de cotización es null (no es PO).
    """
    lg, _lm2 = m2_consistente

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.estrategia_cotizacion is None


@pytest.mark.django_db
def test_importe_parcial_null_no_reporta_inconsistencia(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN un detalle con importe_parcial y ajuste_redondeo NULL (fila legacy)
    WHEN se clasifica la candidata
    THEN se replayean los fallbacks NULL y el estado es NORMAL.
    """
    lg, _po, detalle = po_consistente
    detalle.importe_parcial = None
    detalle.ajuste_redondeo = None
    detalle.save(update_fields=["importe_parcial", "ajuste_redondeo"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL


# ── Clasificador: estado INCONSISTENTE ─────────────────────────────────────────


@pytest.mark.django_db
def test_detalle_incoherente_se_clasifica_como_inconsistente(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN un detalle cuyo importe_parcial + ajuste_redondeo NO cuadra con su
    subtotal
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE con motivo DIFERENCIA_DETALLE y las
    cifras de la diferencia.
    """
    lg, _po, detalle = po_consistente
    detalle.importe_parcial = Decimal("999.00")
    detalle.save(update_fields=["importe_parcial"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert resultado.motivo == MotivoCalculoCandidata.DIFERENCIA_DETALLE
    assert len(resultado.diferencias) == 1
    diferencia = resultado.diferencias[0]
    assert diferencia.campo == "detalle_especialidad"
    assert diferencia.esperado == Decimal("999.00")
    assert diferencia.registrado == SUBTOTAL_PO


@pytest.mark.django_db
def test_subtotal_padre_incoherente_se_clasifica_como_inconsistente(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN un PO cuyo valor declarado no reproduce el subtotal persistido
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE con motivo DIFERENCIA_SUBTOTAL_PADRE.
    """
    lg, po, _detalle = po_consistente
    po.valor_declarado = Decimal("2000000.00")
    po.save(update_fields=["valor_declarado"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert resultado.motivo == MotivoCalculoCandidata.DIFERENCIA_SUBTOTAL_PADRE


@pytest.mark.django_db
def test_habilitadas_sin_acumulacion_se_clasifica_como_inconsistente(
    calculo_service,
    po_habilitadas,
    especialidad_estructuras,
):
    """
    GIVEN un PO de habilitadas cuya diferencia padre − Σ detalles NO está
    respaldada por la fila de acumulación
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE con motivo DIFERENCIA_ACUMULACION.
    """
    lg, _po, _detalle = po_habilitadas

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert resultado.motivo == MotivoCalculoCandidata.DIFERENCIA_ACUMULACION


@pytest.mark.django_db
def test_m2_incoherente_se_clasifica_como_inconsistente(
    calculo_service,
    m2_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación M2 cuyo total no es área × costo_por_m2
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE con motivo DIFERENCIA_TOTAL.
    """
    lg, _lm2 = m2_consistente
    lg.total = Decimal("2500.00")
    lg.save(update_fields=["total"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert resultado.motivo == MotivoCalculoCandidata.DIFERENCIA_TOTAL


# ── Clasificador: estado NO_VERIFICABLE ───────────────────────────────────────


@pytest.mark.django_db
def test_modo_manual_es_no_verificable(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación en modo MANUAL (el monto no viene de la tarifa)
    WHEN se clasifica la candidata
    THEN el estado es NO_VERIFICABLE con motivo MODO_MANUAL.
    """
    lg, _po, _detalle = po_consistente
    lg.modo_calculo = ModoCalculoLiquidacion.MANUAL
    lg.save(update_fields=["modo_calculo"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NO_VERIFICABLE
    assert resultado.motivo == MotivoCalculoCandidata.MODO_MANUAL


@pytest.mark.django_db
def test_legacy_con_evidencia_completa_se_clasifica_como_normal(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación importada del legacy cuyos snapshots persistidos
    permiten replayar la fórmula (valor declarado, porcentajes, detalle)
    WHEN se clasifica la candidata
    THEN el estado es NORMAL: el flag `legacy` NO es un atajo a
    NO_VERIFICABLE.
    """
    lg, _po, _detalle = po_consistente
    lg.legacy = True
    lg.save(update_fields=["legacy"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK


@pytest.mark.django_db
def test_legacy_sin_porcentaje_de_especialidad_es_no_verificable(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación legacy SIN el porcentaje aplicado de la especialidad
    (falta la evidencia persistida para atribuir el importe)
    WHEN se clasifica la candidata
    THEN el estado es NO_VERIFICABLE con el motivo DEL DATO QUE FALTA
    (SIN_TARIFA), no con el motivo genérico LEGACY.
    """
    lg, _po, detalle = po_consistente
    lg.legacy = True
    lg.save(update_fields=["legacy"])
    detalle.porcentaje_aplicado = None
    detalle.save(update_fields=["porcentaje_aplicado"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NO_VERIFICABLE
    assert resultado.motivo == MotivoCalculoCandidata.SIN_TARIFA


@pytest.mark.django_db
def test_legacy_sin_porcentaje_del_padre_es_no_verificable(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación legacy sin el porcentaje de liquidación del padre
    WHEN se clasifica la candidata
    THEN el estado es NO_VERIFICABLE con motivo SIN_DATOS (el dato que falta).
    """
    lg, po, _detalle = po_consistente
    lg.legacy = True
    lg.save(update_fields=["legacy"])
    po.porcentaje_liquidacion = None
    po.save(update_fields=["porcentaje_liquidacion"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NO_VERIFICABLE
    assert resultado.motivo == MotivoCalculoCandidata.SIN_DATOS


@pytest.mark.django_db
def test_total_explicito_es_no_verificable(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN un PO con estrategia TOTAL_EXPLICITO (el total es autoritativo)
    WHEN se clasifica la candidata
    THEN el estado es NO_VERIFICABLE con motivo TOTAL_EXPLICITO.
    """
    lg, po, _detalle = po_consistente
    po.estrategia_cotizacion = EstrategiaCotizacionPO.TOTAL_EXPLICITO
    po.porcentaje_liquidacion = None
    po.save(update_fields=["estrategia_cotizacion", "porcentaje_liquidacion"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NO_VERIFICABLE
    assert resultado.motivo == MotivoCalculoCandidata.TOTAL_EXPLICITO


@pytest.mark.django_db
def test_sin_detalle_de_especialidad_es_no_verificable(
    calculo_service,
    po_consistente,
    especialidad_arquitectura,
):
    """
    GIVEN un PO sin detalle para la especialidad por la que se postula
    WHEN se clasifica la candidata
    THEN el estado es NO_VERIFICABLE con motivo SIN_DETALLE_ESPECIALIDAD.
    """
    lg, _po, _detalle = po_consistente

    resultado = calculo_service.clasificar(lg, especialidad_arquitectura.id)

    assert resultado.estado == EstadoCalculoCandidata.NO_VERIFICABLE
    assert resultado.motivo == MotivoCalculoCandidata.SIN_DETALLE_ESPECIALIDAD


@pytest.mark.django_db
def test_sin_wrapper_po_ni_m2_es_no_verificable(
    calculo_service,
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_inspeccion_obra,
    igv_vigente,
    uit_vigente,
    create_user,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación de un motor sin wrapper PO ni M2 (p.ej. IO)
    WHEN se clasifica la candidata
    THEN el estado es NO_VERIFICABLE con motivo MOTOR_NO_SOPORTADO.
    """
    proyecto = _crear_proyecto(9, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_inspeccion_obra, create_user,
        "EXP-IO", Decimal("100.00"), Decimal("118.00"), igv_vigente, uit_vigente,
    )

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NO_VERIFICABLE
    assert resultado.motivo == MotivoCalculoCandidata.MOTOR_NO_SOPORTADO


@pytest.mark.django_db
def test_legacy_inconsistente_se_reporta_como_inconsistente(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación legacy Y ademas inconsistente
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE: el flag `legacy` ya no opaca el
    veredicto (antes ganaba NO_VERIFICABLE por el atajo LEGACY).
    """
    lg, _po, detalle = po_consistente
    lg.legacy = True
    lg.save(update_fields=["legacy"])
    detalle.importe_parcial = Decimal("999.00")
    detalle.save(update_fields=["importe_parcial"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert resultado.motivo == MotivoCalculoCandidata.DIFERENCIA_DETALLE


# ── Tolerancia S/ 0.02 (inclusiva) ───────────────────────────────────────────


@pytest.mark.django_db
def test_diferencia_de_0_02_exacto_es_normal(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN un detalle que se desvía EXACTAMENTE 0.02 de su importe parcial
    WHEN se clasifica la candidata
    THEN el estado es NORMAL (la tolerancia de 0.02 es INCLUSIVA).
    """
    lg, _po, detalle = po_consistente
    detalle.importe_parcial = SUBTOTAL_PO + Decimal("0.02")
    detalle.save(update_fields=["importe_parcial"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK


@pytest.mark.django_db
def test_diferencia_mayor_a_0_02_es_inconsistente(
    calculo_service,
    po_consistente,
    especialidad_estructuras,
):
    """
    GIVEN un detalle que se desvía MÁS de 0.02 de su importe parcial
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE con motivo DIFERENCIA_DETALLE.
    """
    lg, _po, detalle = po_consistente
    detalle.importe_parcial = SUBTOTAL_PO + Decimal("0.03")
    detalle.save(update_fields=["importe_parcial"])

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert resultado.motivo == MotivoCalculoCandidata.DIFERENCIA_DETALLE


# ── Atribución del importe a la especialidad (nunca / 3) ──────────────────────


@pytest.mark.django_db
def test_tarifa_de_una_especialidad_no_se_divide_por_h(
    calculo_service,
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """
    GIVEN una tarifa de UNA sola especialidad al 0.05 % (padre 0.05 %)
    aunque el snapshot persista H = 3 especialidades habilitadas
    WHEN se clasifica la candidata
    THEN el estado es NORMAL: el importe de la especialidad NO se divide por
    H = 3 (la atribución sale del porcentaje persistido, no de un divisor
    constante ni del número de candidatas).
    """
    proyecto = _crear_proyecto(30, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_edificacion, create_user,
        "EXP-PO-UNA-ESP", SUBTOTAL_PO, TOTAL_PO, igv_vigente, uit_vigente,
    )
    po = _crear_po(
        lg,
        valor_declarado=Decimal("2000000.00"),
        porcentaje_liquidacion=Decimal("0.0005"),
        porcentaje_tarifa=Decimal("0.0005"),
        habilitadas=3,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    _crear_detalle(
        po, especialidad_estructuras,
        porcentaje_aplicado=Decimal("0.0005"),
        subtotal=SUBTOTAL_PO,
        importe_parcial=SUBTOTAL_PO,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK


@pytest.mark.django_db
def test_tarifa_0_15_repartida_en_h3_atribuye_0_05_a_la_especialidad(
    calculo_service,
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """
    GIVEN un total de 0.15 % repartido entre H = 3 especialidades
    habilitadas (cuota unitaria f = 0.05 %) con un solo participante
    WHEN se clasifica la candidata
    THEN el estado es NORMAL: la especialidad seleccionada se lleva el 0.05 %
    (un tercio del padre), y la diferencia no distribuida queda respaldada por
    la acumulación persistida.
    """
    proyecto = _crear_proyecto(31, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_edificacion, create_user,
        "EXP-PO-H3-CUOTA", SUBTOTAL_HABILITADAS, TOTAL_HABILITADAS,
        igv_vigente, uit_vigente,
    )
    po = _crear_po(
        lg,
        porcentaje_liquidacion=PORCENTAJE_HABILITADAS,
        estrategia=EstrategiaCotizacionPO.TARIFA_HABILITADAS_PARTICIPANTES,
        habilitadas=3,
        porcentaje_tarifa=Decimal("0.0010"),
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    _crear_detalle(
        po, especialidad_estructuras,
        porcentaje_aplicado=Decimal("0.0010"),
        subtotal=CUOTA_HABILITADAS,
        importe_parcial=CUOTA_HABILITADAS,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    LiquidacionPorcentajeObraAcumulacion.objects.create(
        liquidacion_porcentaje=po,
        porcentaje_acumulado=Decimal("0.0020"),
        subtotal_acumulado=ACUMULADO_HABILITADAS,
    )

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK


@pytest.mark.django_db
def test_atribucion_dividida_por_h_de_mas_es_inconsistente(
    calculo_service,
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """
    GIVEN una tarifa de UNA sola especialidad al 0.05 % cuyo detalle se cobró
    como si el padre se dividiera entre H = 3 (un tercio del padre)
    WHEN se clasifica la candidata
    THEN el estado es INCONSISTENTE con motivo
    DIFERENCIA_ATRIBUCION_ESPECIALIDAD: el importe no corresponde al
    porcentaje que le corresponde.
    """
    proyecto = _crear_proyecto(32, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_edificacion, create_user,
        "EXP-PO-ATRIB", SUBTOTAL_PO, TOTAL_PO, igv_vigente, uit_vigente,
    )
    po = _crear_po(
        lg,
        valor_declarado=Decimal("2000000.00"),
        porcentaje_liquidacion=Decimal("0.0005"),
        porcentaje_tarifa=Decimal("0.0005"),
        habilitadas=3,
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )
    _crear_detalle(
        po, especialidad_estructuras,
        porcentaje_aplicado=Decimal("0.0005"),
        subtotal=Decimal("333.33"),
        importe_parcial=Decimal("333.33"),
        tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
    )

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.INCONSISTENTE
    assert (
        resultado.motivo
        == MotivoCalculoCandidata.DIFERENCIA_ATRIBUCION_ESPECIALIDAD
    )
    atribucion = resultado.diferencias[0]
    assert atribucion.campo == "atribucion_especialidad"
    assert atribucion.esperado == SUBTOTAL_PO
    assert atribucion.registrado == Decimal("333.33")


# ── Motor M2: el total se recorta con el derecho aplicado ───────────────────


@pytest.mark.django_db
def test_m2_recortado_por_el_piso_es_normal(
    calculo_service,
    db,
    municipalidad,
    ubigeo_distrito,
    tipo_habilitacion_urbana,
    tarifa_m2_hu,
    derecho_m2_vigente,
    igv_vigente,
    uit_vigente,
    create_user,
    especialidad_estructuras,
):
    """
    GIVEN una liquidación M2 cuyo bruto (área × costo) queda POR DEBAJO del
    derecho mínimo aplicado
    WHEN se clasifica la candidata
    THEN el estado es NORMAL: el motor recorta el total con el piso y deriva
    el subtotal del total YA recortado.
    """
    proyecto = _crear_proyecto(33, municipalidad, ubigeo_distrito)
    lg = _crear_liquidacion(
        proyecto, municipalidad, tipo_habilitacion_urbana, create_user,
        "EXP-M2-PISO", Decimal("423.73"), Decimal("500.00"),
        igv_vigente, uit_vigente,
    )
    lm2 = LiquidacionPorMetroCuadrado.objects.create(
        liquidacion_general=lg,
        area_m2=Decimal("10.00"),
        costo_por_m2=COSTO_M2,
        derecho_minimo=derecho_m2_vigente.derecho_minimo,
        derecho_maximo=derecho_m2_vigente.derecho_maximo,
        tarifa_aplicada=tarifa_m2_hu,
        derecho=derecho_m2_vigente,
    )

    resultado = calculo_service.clasificar(lg, especialidad_estructuras.id)

    assert resultado.estado == EstadoCalculoCandidata.NORMAL
    assert resultado.motivo == MotivoCalculoCandidata.OK


# ── Cableado end-to-end: core → orchestrator → presenter → schema ────────────


def _crear_delegado(cip: str, dni: str) -> Delegado:
    return Delegado.objects.create(
        perfil_ingeniero=PerfilIngeniero.objects.create(
            cip=cip,
            dni=dni,
            nombres="Nombre",
            apellido_paterno="Apellido",
            apellido_materno="Materno",
            correo_personal=f"{cip}@test.com",
        ),
    )


def _crear_operacion(delegado, municipalidad, especialidad, tipo_liquidacion):
    """Operatividad TITULAR vigente (con su periodo abierto)."""
    operacion = DelegadoOperacion.objects.create(
        delegado=delegado,
        municipalidad=municipalidad,
        tipo="TITULAR",
        especialidad_revision=especialidad,
        tipo_liquidacion=tipo_liquidacion,
    )
    DelegadoOperacionPeriodo.objects.create(
        delegado_municipalidad=operacion,
        periodo_inicio=date.today() - timedelta(days=30),
        periodo_fin=None,
    )
    return operacion


@pytest.mark.django_db
def test_orchestrator_expone_el_bloque_calculo(
    orchestrator,
    municipalidad,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    especialidades_disponibles_edificacion,
    po_consistente,
):
    """
    GIVEN una candidata PO coherente en una operatividad vigente
    WHEN se listan las candidatas paginadas
    THEN cada item trae el bloque `calculo` con estado NORMAL.
    """
    lg, _po, _detalle = po_consistente
    delegado = _crear_delegado("555001", "55500111")
    operacion = _crear_operacion(
        delegado, municipalidad, especialidad_estructuras, tipo_edificacion
    )

    resultado = orchestrator.list_candidatas_delegado_proceso_paginated(
        cip="555001",
        delegado_operacion_id=operacion.id,
    )

    assert resultado.total == 1
    assert len(resultado.items) == 1
    calculo = resultado.items[0].calculo
    assert calculo.estado == EstadoCalculoCandidata.NORMAL
    assert calculo.motivo == MotivoCalculoCandidata.OK
    assert calculo.estrategia_cotizacion == EstrategiaCotizacionPO.NORMAL_SELECCIONADAS


@pytest.mark.django_db
def test_presenter_mapea_el_bloque_calculo_anidado(
    presentador,
    orchestrator,
    municipalidad,
    tipo_edificacion,
    especialidad_estructuras,
    especialidades_disponibles_edificacion,
    po_consistente,
):
    """
    GIVEN una candidata con el bloque `calculo` poblado
    WHEN se presenta (paginado y legacy)
    THEN el presenter expone UN bloque `calculo` anidado con los mismos datos.
    """
    _lg, _po, _detalle = po_consistente
    delegado = _crear_delegado("555002", "55500222")
    operacion = _crear_operacion(
        delegado, municipalidad, especialidad_estructuras, tipo_edificacion
    )

    paginado = orchestrator.list_candidatas_delegado_proceso_paginated(
        cip="555002",
        delegado_operacion_id=operacion.id,
    )
    presentado = presentador.present_candidatas_paginated(paginado)

    assert len(presentado.items) == 1
    calculo = presentado.items[0].calculo
    assert calculo.estado == EstadoCalculoCandidata.NORMAL
    assert calculo.motivo == MotivoCalculoCandidata.OK
    assert calculo.estrategia_cotizacion == EstrategiaCotizacionPO.NORMAL_SELECCIONADAS
    assert calculo.diferencias == []

    legacy = orchestrator.list_candidatas_delegado_proceso(
        cip="555002",
        municipalidad_id=municipalidad.id,
        tipo_liquidacion_id=tipo_edificacion.id,
        tipo_delegado="TITULAR",
    )
    presentado_legacy = presentador.present_candidatas(legacy)

    assert len(presentado_legacy.candidatas) == 1
    assert (
        presentado_legacy.candidatas[0].calculo.estado
        == EstadoCalculoCandidata.NORMAL
    )


@pytest.mark.django_db
def test_el_contrato_calculo_es_aditivo_y_no_muta_la_candidata(
    orchestrator,
    presentador,
    municipalidad,
    tipo_edificacion,
    especialidad_estructuras,
    especialidades_disponibles_edificacion,
    po_consistente,
):
    """
    GIVEN la lista de candidatas paginada
    WHEN se presenta
    THEN los campos previos de la candidata siguen intactos (payload aditivo).
    """
    _lg, _po, _detalle = po_consistente
    delegado = _crear_delegado("555003", "55500333")
    operacion = _crear_operacion(
        delegado, municipalidad, especialidad_estructuras, tipo_edificacion
    )

    paginado = orchestrator.list_candidatas_delegado_proceso_paginated(
        cip="555003",
        delegado_operacion_id=operacion.id,
    )
    presentado = presentador.present_candidatas_paginated(paginado)
    item = presentado.items[0]

    assert item.expediente == "EXP-PO-OK"
    assert item.numero_revision == 1
    assert item.tipo_delegado == "TITULAR"
    assert item.sub_total == float(SUBTOTAL_PO)
    assert item.total == float(TOTAL_PO)


# ── N+1 ───────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_el_clasificador_no_hace_queries_con_el_precargue(
    core_service,
    calculo_service,
    municipalidad,
    tipo_edificacion,
    especialidad_estructuras,
    especialidades_disponibles_edificacion,
    po_consistente,
):
    """
    GIVEN una candidata cargada con el precargue de la query
    WHEN se clasifica
    THEN NO se ejecuta ninguna query (el clasificador es puro sobre snapshots).
    """
    _lg, _po, _detalle = po_consistente
    delegado = _crear_delegado("555004", "55500444")
    operacion = _crear_operacion(
        delegado, municipalidad, especialidad_estructuras, tipo_edificacion
    )

    tuplas, _total = core_service.get_candidatas_for_delegado_paginated(
        delegado, date.today(), operacion=operacion, page=1, page_size=20,
    )
    liq = tuplas[0][0]

    with CaptureQueriesContext(connection) as contexto:
        calculo_service.clasificar(liq, especialidad_estructuras.id)

    assert contexto.captured_queries == []


@pytest.mark.django_db
def test_el_precargue_mantiene_constante_el_numero_de_queries(
    core_service,
    municipalidad,
    ubigeo_distrito,
    tipo_edificacion,
    especialidad_estructuras,
    tarifa_porcentaje_obra_estructuras,
    especialidades_disponibles_edificacion,
    igv_vigente,
    uit_vigente,
    create_user,
):
    """
    GIVEN 1 y luego 3 candidatas PO
    WHEN se listan las candidatas paginadas
    THEN el número de queries es el MISMO (el precargue evita el N+1).
    """
    delegado = _crear_delegado("555005", "55500555")
    operacion = _crear_operacion(
        delegado, municipalidad, especialidad_estructuras, tipo_edificacion
    )

    for indice in range(3):
        proyecto = _crear_proyecto(20 + indice, municipalidad, ubigeo_distrito)
        lg = _crear_liquidacion(
            proyecto, municipalidad, tipo_edificacion, create_user,
            f"EXP-NQ-{indice}", SUBTOTAL_PO, TOTAL_PO, igv_vigente, uit_vigente,
        )
        po = _crear_po(lg, tarifa_aplicada=tarifa_porcentaje_obra_estructuras)
        _crear_detalle(
            po, especialidad_estructuras,
            tarifa_aplicada=tarifa_porcentaje_obra_estructuras,
        )

    def _contar() -> int:
        with CaptureQueriesContext(connection) as contexto:
            core_service.get_candidatas_for_delegado_paginated(
                delegado, date.today(), operacion=operacion, page=1, page_size=20,
            )
        return len(contexto.captured_queries)

    queries_con_una = _contar()
    queries_con_tres = _contar()

    assert queries_con_una == queries_con_tres
