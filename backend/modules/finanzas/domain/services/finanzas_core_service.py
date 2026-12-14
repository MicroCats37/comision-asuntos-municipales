"""
FinanzasCoreService — ORM queries for finanzas entities.

Pure ORM access. No business logic.
"""

import uuid
from datetime import date
from typing import Optional

from decimal import Decimal
from django.db.models import Exists, OuterRef, Prefetch, Q

from modules.finanzas.domain.models.impuestos import IGV, UIT
from modules.finanzas.domain.models.descuento_inspector import (
    EscalaDescuentoInspector,
    RangoDescuentoInspector,
)
from modules.finanzas.domain.models.tasa_delegado import TasaDelegado
from modules.finanzas.domain.models.recibo_honorario_inspector_mensual import (
    ReciboHonorarioInspectorMensual,
)
from modules.finanzas.domain.models.recibo_honorario_delegado_mensual import (
    ReciboHonorarioDelegadoMensual,
)
from modules.finanzas.domain.models.detalle_honorario_inspector import (
    DetalleHonorarioInspector,
)
from modules.finanzas.domain.models.detalle_honorario_delegado import (
    DetalleHonorarioDelegado,
)
from modules.finanzas.domain.models.registro_pago_inspector import (
    RegistroPagoInspector,
)
from modules.liquidaciones.domain.models.inspector import (
    Inspector,
    LiquidacionInspector,
)
from modules.liquidaciones.domain.models.delegado import (
    Delegado,
    DelegadoOperacion,
    LiquidacionDelegado,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_general.liquidacion import (
    LiquidacionGeneral,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_general.comprobante import (
    LiquidacionComprobante,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.liquidacion_tipo import (
    LiquidacionPorCategoriaVisitas,
    LiquidacionPorcentajeObraDetalle,
)
from modules.liquidaciones.domain.services.core.liquidacion_tipo.liquidacion_continuidad_visitas_core_service import (
    LiquidacionContinuidadVisitasCoreService,
)
from modules.liquidaciones.domain.constants import EstadoLiquidacion
from core.exceptions import ConflictError, NotFoundError

# ── Liquidaciones específicas (OneToOne inversas) ─────────────────────────────────
# Cada tipo de liquidación tiene su tabla específica con el campo `numero`.
# Resolverlas con `getattr(lg, related_name)` sin select_related dispara una
# query POR DETALLE (N+1). Con select_related entran en el mismo JOIN.
#
# Espejo de RELATED_NAME_BY_TIPO de los helpers del RH Delegado.
RELATED_NAME_ESPECIFICAS_LIQUIDACION = (
    "edificaciones",
    "taludes",
    "habilitacion_urbana",
    "mecanica_suelos",
    "inspeccion_obra",
    "impacto_vial",
)

# select_related de los detalles del RH Delegado: cabecera + tipo + las
# liquidaciones específicas (para el número) — todo en el mismo JOIN.
_SELECT_RELATED_DETALLE_RH_DELEGADO = (
    "liquidacion_delegado__liquidacion",
    "liquidacion_delegado__delegado_operacion",
    # PO wrapper — estrategia_cotizacion / total_explicito.
    "liquidacion_delegado__liquidacion__liquidacion_porcentaje_obra",
    # Tipo de la liquidación (para resolver la específica correcta).
    "liquidacion_delegado__liquidacion__tipo_liquidacion",
) + tuple(
    f"liquidacion_delegado__liquidacion__{nombre}"
    for nombre in RELATED_NAME_ESPECIFICAS_LIQUIDACION
)


def _parse_periodo_year(periodo: str) -> Optional[int]:
    """Extrae el año (int) de un periodo 'YYYY-MM'. None si no parseable."""
    try:
        return int(str(periodo).split("-")[0])
    except (ValueError, TypeError, IndexError):
        return None


def _parse_periodo_mes(periodo: str) -> Optional[int]:
    """Extrae el mes (int, 1-12) de un periodo 'YYYY-MM'. None si no parseable."""
    try:
        return int(str(periodo).split("-")[1])
    except (ValueError, TypeError, IndexError):
        return None


# ── RH Delegado Tipo Liquidación Classification ──────────────────────────────────

PO_TIPO_LIQUIDACION_CODES = frozenset(
    {
        "EDIFICACION",
        "IMPACTO_VIAL",
        "TALUDES",
    }
)

M2_TIPO_LIQUIDACION_CODES = frozenset(
    {
        "HABILITACION_URBANA",
        "MECANICA_SUELOS",
    }
)

# Sentinel values for the strategy returned by get_liquidacion_tipo_estrategia_rh.
TIPO_LIQUIDACION_ESTRATEGIA_RH_DETAIL = "detail"
TIPO_LIQUIDACION_ESTRATEGIA_RH_DIRECT = "direct"


def get_liquidacion_tipo_estrategia_rh(
    tipo_liquidacion_codigo: str,
) -> str:
    """
    Clasifica el tipo de liquidación según la estrategia de extracción de base imponible
    usada en el RH del Delegado Operativo.

    Strategy ``detail`` (PO / Porcentaje de Obra):
        La base imponible se extrae de LiquidacionPorcentajeObraDetalle.subtotal
        filtrado por especialidad_revision. Usado para EDIFICACION, IMPACTO_VIAL, TALUDES.

    Strategy ``direct`` (M2 / Por Metro Cuadrado):
        La base imponible es LiquidacionGeneral.sub_total directamente, sin distribución
        por especialidad. Usado para HABILITACION_URBANA, MECANICA_SUELOS.

    Args:
        tipo_liquidacion_codigo: Valor ``codigo`` del TipoLiquidacion, ej. "EDIFICACION",
            "HABILITACION_URBANA".

    Returns:
        TIPO_LIQUIDACION_ESTRATEGIA_RH_DETAIL o TIPO_LIQUIDACION_ESTRATEGIA_RH_DIRECT.

    Raises:
        ValueError: Cuando el código de tipo de liquidación no es soportado para RH Delegado.
    """
    if tipo_liquidacion_codigo in PO_TIPO_LIQUIDACION_CODES:
        return TIPO_LIQUIDACION_ESTRATEGIA_RH_DETAIL
    if tipo_liquidacion_codigo in M2_TIPO_LIQUIDACION_CODES:
        return TIPO_LIQUIDACION_ESTRATEGIA_RH_DIRECT
    raise ValueError(
        f"Tipo de liquidación '{tipo_liquidacion_codigo}' no soportado en RH Delegado. "
        f"Códigos soportados para estrategia 'detail': {sorted(PO_TIPO_LIQUIDACION_CODES)}. "
        f"Códigos soportados para estrategia 'direct': {sorted(M2_TIPO_LIQUIDACION_CODES)}."
    )


class FinanzasCoreService:
    """
    Core service for querying IGV, UIT, and RH Mensual records.
    """

    def get_igv_vigente(self) -> Optional[IGV]:
        """
        Obtiene el registro de IGV actualmente vigente.

        Returns:
            Instancia de IGV sin periodo_fin, o None si no se encuentra.
        """
        return IGV.objects.vigente()

    def get_uit_vigente(self) -> Optional[UIT]:
        """
        Obtiene el registro de UIT actualmente vigente.

        Returns:
            Instancia de UIT sin periodo_fin, o None si no se encuentra.
        """
        return UIT.objects.vigente()

    # ── Escala de Descuento para Inspectores ───────────────────────────────────

    def get_escala_descuento_vigente(
        self, fecha: date | None = None
    ) -> Optional[EscalaDescuentoInspector]:
        """
        Get the currently active EscalaDescuentoInspector (with its rangos).

        Uses the VigenciaModel.vigentes() manager and returns the most recent.

        Args:
            fecha: Optional date to check against. Defaults to today.

        Returns:
            EscalaDescuentoInspector instance with rangos prefetched, or None.
        """
        if fecha is None:
            fecha = date.today()
        return (
            EscalaDescuentoInspector.objects.vigentes(fecha)
            .prefetch_related("rangos")
            .order_by("-periodo_inicio")
            .first()
        )

    # ── Tasa de Delegado ─────────────────────────────────────────────────────────

    def get_tasa_delegado_vigente(
        self, tipo_liquidacion, fecha: date | None = None
    ) -> Optional[TasaDelegado]:
        """
        Get the currently active TasaDelegado for a given TipoLiquidacion.

        Uses the TasaDelegadoQuerySet.vigentes() manager, filters by the
        tipo_liquidacion, and returns the most recent.

        Args:
            tipo_liquidacion: TipoLiquidacion instance or PK to scope the lookup.
            fecha: Optional date to check against. Defaults to today.

        Returns:
            TasaDelegado instance or None.
        """
        if fecha is None:
            fecha = date.today()
        return (
            TasaDelegado.objects.vigentes(fecha)
            .filter(tipo_liquidacion=tipo_liquidacion)
            .order_by("-periodo_inicio")
            .first()
        )

    def get_tasas_delegado_vigentes_por_tipo(
        self,
        tipo_liquidacion_ids: Optional[list[uuid.UUID]] = None,
        fecha: date | None = None,
    ) -> dict[uuid.UUID, TasaDelegado]:
        """
        Devuelve el TasaDelegado vigente de cada tipo de liquidación en UNA query.

        Existe para eliminar el N+1 de `get_tasa_delegado_vigente()`: al construir
        el listado de RH Delegados se necesita la tasa de cada RH, y llamarla por
        fila genera una query por RH (y peor con `sin_paginacion`, donde se
        recorre el conjunto completo).

        Como hay pocos tipos de liquidación (6), se piden TODOS juntos y se
        devuelve un mapa por `tipo_liquidacion_id`.

        Args:
            tipo_liquidacion_ids: IDs de los tipos a consultar. Si es None,
                devuelve las tasas vigentes de todos los tipos.
            fecha: Fecha de vigencia. Defaults a hoy.

        Returns:
            Dict {tipo_liquidacion_id: TasaDelegado} con la tasa vigente más
            reciente de cada tipo (mismo criterio que `.first()`).
        """
        if fecha is None:
            fecha = date.today()
        qs = TasaDelegado.objects.vigentes(fecha).order_by("-periodo_inicio")
        if tipo_liquidacion_ids is not None:
            qs = qs.filter(tipo_liquidacion_id__in=tipo_liquidacion_ids)
        mapa: dict[uuid.UUID, TasaDelegado] = {}
        for tasa in qs:
            # El queryset viene ordenado por -periodo_inicio: el primero de cada
            # tipo es el más reciente (equivalente a .first() por tipo).
            mapa.setdefault(tasa.tipo_liquidacion_id, tasa)
        return mapa

    def get_rango_para_monto(
        self,
        escala: EscalaDescuentoInspector,
        monto: Decimal,
    ) -> Optional[RangoDescuentoInspector]:
        """
        Get the RangoDescuentoInspector that applies to a given monto.

        Rule: applies when monto_minimo <= monto < monto_maximo, or
        monto >= monto_minimo when monto_maximo is None (sin tope superior).

        Args:
            escala: EscalaDescuentoInspector instance (rangos must be loaded).
            monto: Monto to classify.

        Returns:
            RangoDescuentoInspector or None if no range matches.
        """
        rangos = escala.rangos.all().order_by("monto_minimo")
        for rango in rangos:
            if rango.monto_maximo is None:
                if monto >= rango.monto_minimo:
                    return rango
            elif rango.monto_minimo <= monto < rango.monto_maximo:
                return rango
        return None

    # ── RH Inspector Mensual ───────────────────────────────────────────────────────

    def get_inspector_by_cip(self, cip: str) -> Optional[Inspector]:
        """
        Get an Inspector by CIP from the related perfil_ingeniero.

        Args:
            cip: CIP code from the engineer's profile.

        Returns:
            Inspector instance or None if not found.
        """
        return (
            Inspector.objects.select_related("perfil_ingeniero")
            .filter(perfil_ingeniero__cip=cip)
            .first()
        )

    def get_liquidacion_por_expediente(
        self, expediente: str
    ) -> Optional[LiquidacionGeneral]:
        """
        Get a LiquidacionGeneral by expediente.

        Args:
            expediente: Expediente identifier.

        Returns:
            LiquidacionGeneral instance or None if not found.
        """
        return (
            LiquidacionGeneral.objects.select_related("tipo_liquidacion")
            .filter(expediente=expediente)
            .first()
        )

    def get_liquidacion_general_by_id(
        self, liquidacion_general_id: int
    ) -> Optional[LiquidacionGeneral]:
        """
        Get a LiquidacionGeneral by primary key.

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.

        Returns:
            LiquidacionGeneral instance or None if not found.
        """
        return (
            LiquidacionGeneral.objects.select_related("tipo_liquidacion")
            .filter(id=liquidacion_general_id)
            .first()
        )

    def list_liquidaciones_generales_por_expediente_io(
        self,
        expediente: str,
    ) -> list[LiquidacionGeneral]:
        """
        Liquidaciones de INSPECCIÓN DE OBRA que tienen el expediente dado.

        La resolución del expediente en el RH del inspector NO puede elegir una
        liquidación al azar: sólo se devuelven las liquidaciones que realmente
        tienen IO (``LiquidacionPorCategoriaVisitas``), de modo que un
        expediente compartido con otro tipo de liquidación nunca se resuelve
        por error. Si el expediente es ambiguo (más de una IO), el flujo
        responde 409 en vez de escribir sobre una liquidación arbitraria.

        Args:
            expediente: Expediente persistido de la liquidación.

        Returns:
            Lista de LiquidacionGeneral (puede estar vacía).
        """
        ids_io = list(
            LiquidacionPorCategoriaVisitas.objects.filter(
                liquidacion_general__expediente=expediente,
            ).values_list("liquidacion_general_id", flat=True)
        )
        if not ids_io:
            return []
        return list(LiquidacionGeneral.objects.filter(id__in=ids_io))

    def actualizar_expediente_liquidacion_general(
        self,
        liquidacion_general_id: str | int,
        expediente: str,
    ) -> LiquidacionGeneral:
        """
        Actualiza SOLO el expediente de una LiquidacionGeneral.

        Reglas de negocio:
        - 404 si la liquidación no existe.
        - 409 ``LIQUIDACION_PAGADA_NOT_EDITABLE`` si la liquidación está PAGADA
          (misma semántica que ``LiquidacionGeneralOrchestrator``): una
          liquidación pagada no es editable.

        NO abre transacción propia: hereda la del flujo que la invoca (el
        guardado del RH). El llamador es responsable de comparar el valor
        ANTES de llamar: un valor igual al persistido es un no-op y no debe
        llegar aquí (ni disparar el guard de PAGADA).

        Args:
            liquidacion_general_id: PK de la LiquidacionGeneral.
            expediente: Nuevo valor del expediente ("" = limpiar).

        Returns:
            La LiquidacionGeneral con el expediente persistido.

        Raises:
            NotFoundError: Si la liquidación no existe.
            ConflictError: Si la liquidación está en estado PAGADA.
        """
        liquidacion = self.get_liquidacion_general_by_id(liquidacion_general_id)
        if not liquidacion:
            raise NotFoundError(
                resource="LiquidacionGeneral",
                detail=f"Liquidación con id='{liquidacion_general_id}' no encontrada",
            )

        if liquidacion.estado == EstadoLiquidacion.PAGADA:
            raise ConflictError(
                message=(
                    "No se puede editar una liquidación en estado PAGADA. "
                    "Solo las liquidaciones PENDIENTE son editables."
                ),
                code="LIQUIDACION_PAGADA_NOT_EDITABLE",
            )

        liquidacion.expediente = expediente
        # `updated_at` se incluye explícitamente: con `update_fields` Django
        # no refresca los campos `auto_now` salvo que se listen.
        liquidacion.save(update_fields=["expediente", "updated_at"])
        return liquidacion

    def get_liquidacion_general_with_comprobantes(
        self, liquidacion_general_id: int
    ) -> Optional[LiquidacionGeneral]:
        """
        Get a LiquidacionGeneral with active comprobante prefetched.

        Used by RH Delegado cotizar to avoid N+1 queries when accessing
        comprobante_activo (where activo=True).

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.

        Returns:
            LiquidacionGeneral instance or None if not found.
        """
        active_comprobantes = LiquidacionComprobante.objects.filter(
            activo=True
        ).order_by("-fecha_emision", "-id")
        return (
            LiquidacionGeneral.objects.select_related(
                "tipo_liquidacion",
                # PO wrapper — needed for estrategia_cotizacion / total_explicito.
                # LEFT OUTER JOIN: M2 and Visitas liquidations have no PO row.
                "liquidacion_porcentaje_obra",
            )
            .filter(id=liquidacion_general_id)
            .prefetch_related(
                Prefetch(
                    "comprobantes",
                    queryset=active_comprobantes,
                    to_attr="comprobantes_activos",
                )
            )
            .first()
        )

    def get_liquidacion_categoria_visitas(
        self, liquidacion_general_id: int
    ) -> Optional[LiquidacionPorCategoriaVisitas]:
        """
        Get the LiquidacionPorCategoriaVisitas for a given LiquidacionGeneral.

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.

        Returns:
            LiquidacionPorCategoriaVisitas instance or None if not found.
        """
        return LiquidacionPorCategoriaVisitas.objects.filter(
            liquidacion_general_id=liquidacion_general_id
        ).select_related(
            "liquidacion_general",
            "continuidad",
        ).first()

    def get_liquidacion_categoria_visitas_by_id(
        self, lcv_id: int | str
    ) -> Optional[LiquidacionPorCategoriaVisitas]:
        """
        Get a LiquidacionPorCategoriaVisitas by its primary key (UUID).

        Args:
            lcv_id: PK of the LiquidacionPorCategoriaVisitas (UUID string or int).

        Returns:
            LiquidacionPorCategoriaVisitas instance or None if not found.
        """
        return LiquidacionPorCategoriaVisitas.objects.filter(id=str(lcv_id)).select_related(
            "liquidacion_general",
            "continuidad",
        ).first()

    def get_liquidacion_inspector(
        self,
        liquidacion_categoria_visitas_id: int,
        inspector_id: int,
    ) -> Optional[LiquidacionInspector]:
        """
        Get a LiquidacionInspector for a specific (IO, inspector) pair.

        Args:
            liquidacion_categoria_visitas_id: PK of the LiquidacionPorCategoriaVisitas.
            inspector_id: PK of the Inspector.

        Returns:
            LiquidacionInspector instance or None if not found.
        """
        return LiquidacionInspector.objects.filter(
            liquidacion_id=liquidacion_categoria_visitas_id,
            inspector_id=inspector_id,
        ).first()

    def get_liquidacion_inspector_by_id(
        self,
        liquidacion_inspector_id: int | str,
    ) -> Optional[LiquidacionInspector]:
        """
        Get a LiquidacionInspector by its primary key.

        Args:
            liquidacion_inspector_id: PK of the LiquidacionInspector.

        Returns:
            LiquidacionInspector instance or None if not found.
        """
        return LiquidacionInspector.objects.filter(
            id=str(liquidacion_inspector_id)
        ).first()

    def update_liquidacion_inspector_periodo_mes(
        self,
        liquidacion_inspector_id: int | str,
        periodo: int,
        mes: int,
    ) -> None:
        """Update period fields for an existing LiquidacionInspector row."""
        liquidacion_inspector = LiquidacionInspector.objects.get(
            pk=liquidacion_inspector_id,
        )
        liquidacion_inspector.periodo = periodo
        liquidacion_inspector.mes = mes
        liquidacion_inspector.save(update_fields=["periodo", "mes", "updated_at"])

    def list_liquidaciones_inspector_por_categoria_visitas(
        self,
        liquidacion_categoria_visitas_id: int | str,
    ) -> list[LiquidacionInspector]:
        """
        Return every LiquidacionInspector linked to a LiquidacionPorCategoriaVisitas.

        The ledger (RegistroPagoInspector) is shared per IO, so every inspector
        assignment of that IO is affected when the ledger changes.
        """
        return list(
            LiquidacionInspector.objects.filter(
                liquidacion_id=liquidacion_categoria_visitas_id,
            ).select_related("inspector")
        )

    def get_ultimo_registro_pago_periodo(
        self,
        liquidacion_categoria_visitas_id: int | str,
    ) -> tuple[int, int] | None:
        """
        Return the (periodo, mes) of the most recent payment ledger row.

        Returns None when the IO has no payment rows left.
        """
        registro = (
            RegistroPagoInspector.objects.filter(
                liquidacion_por_categoria_visitas_id=liquidacion_categoria_visitas_id,
                periodo__isnull=False,
                mes__isnull=False,
            )
            .order_by("-periodo", "-mes")
            .first()
        )
        if registro is None:
            return None
        return registro.periodo, registro.mes

    def recalcular_marcador_periodo_inspector(
        self,
        liquidacion_inspector_id: int | str,
    ) -> tuple[int | None, int | None]:
        """
        Recalculate a LiquidacionInspector period marker from the remaining ledger.

        The marker reflects the latest payment ledger row of the IO. When no
        ledger row remains the marker is cleared (periodo=None, mes=None).

        Returns:
            Tuple (periodo, mes) after recalculation.
        """
        liquidacion_inspector = LiquidacionInspector.objects.filter(
            id=liquidacion_inspector_id
        ).first()
        if liquidacion_inspector is None:
            return (None, None)

        ultimo = self.get_ultimo_registro_pago_periodo(
            liquidacion_inspector.liquidacion_id,
        )
        nuevo_periodo = ultimo[0] if ultimo else None
        nuevo_mes = ultimo[1] if ultimo else None

        if (
            liquidacion_inspector.periodo != nuevo_periodo
            or liquidacion_inspector.mes != nuevo_mes
        ):
            liquidacion_inspector.periodo = nuevo_periodo
            liquidacion_inspector.mes = nuevo_mes
            liquidacion_inspector.save(update_fields=["periodo", "mes", "updated_at"])

        return (nuevo_periodo, nuevo_mes)

    def recalcular_marcadores_periodo_inspector(
        self,
        liquidacion_categoria_visitas_ids,
    ) -> dict[str, tuple[int | None, int | None]]:
        """
        Recalculate every affected LiquidacionInspector period marker.

        Args:
            liquidacion_categoria_visitas_ids: IDs of the IOs whose ledger changed.

        Returns:
            Dict mapping liquidacion_inspector id -> (periodo, mes).
        """
        marcadores: dict[str, tuple[int | None, int | None]] = {}
        for lcv_id in dict.fromkeys(liquidacion_categoria_visitas_ids):
            if lcv_id is None:
                continue
            for (
                liquidacion_inspector
            ) in self.list_liquidaciones_inspector_por_categoria_visitas(
                lcv_id,
            ):
                marcadores[str(liquidacion_inspector.id)] = (
                    self.recalcular_marcador_periodo_inspector(liquidacion_inspector.id)
                )
        return marcadores

    def get_registro_pago(
        self,
        liquidacion_categoria_visitas_id: int,
        periodo: int,
        mes: int,
    ) -> Optional[RegistroPagoInspector]:
        """
        Get a RegistroPagoInspector for a specific (IO, periodo, mes) tuple.

        Args:
            liquidacion_categoria_visitas_id: PK of the LiquidacionPorCategoriaVisitas.
            periodo: Year of the period (int, e.g. 2026).
            mes: Month of the period (int, 1-12).

        Returns:
            RegistroPagoInspector instance or None if not found.
        """
        return RegistroPagoInspector.objects.filter(
            liquidacion_por_categoria_visitas_id=liquidacion_categoria_visitas_id,
            periodo=periodo,
            mes=mes,
        ).first()

    def upsert_registro_pago(
        self,
        liquidacion_categoria_visitas_id: int | str,
        periodo: int,
        mes: int,
        inspecciones_pagadas: int,
        recibo_mensual_id: int | str | None = None,
    ) -> RegistroPagoInspector:
        """
        Create a RegistroPagoInspector row for one RH payment event.

        Args:
            liquidacion_categoria_visitas_id: PK of the LiquidacionPorCategoriaVisitas.
            periodo: Year of the period (int, e.g. 2026).
            mes: Month of the period (int, 1-12).
            inspecciones_pagadas: Number of inspections paid in this RH.
            recibo_mensual_id: Optional FK to ReciboHonorarioInspectorMensual
                to link the payment record to its parent RH.

        Returns:
            Created RegistroPagoInspector instance.
        """
        return RegistroPagoInspector.objects.create(
            liquidacion_por_categoria_visitas_id=liquidacion_categoria_visitas_id,
            periodo=periodo,
            mes=mes,
            inspecciones_pagadas=inspecciones_pagadas,
            fecha_registro=date.today(),
            recibo_mensual_id=recibo_mensual_id,
        )

    def crear_rh_inspector_mensual(
        self,
        inspector_id: int | str,
        periodo: int,
        mes: int,
        escala_id: int | str,
        sub_total: Decimal,
        descuento: Decimal,
        honorarios: Decimal,
        tasa_descuento: Decimal | None = None,
        inspector_operacion_id: int | str | None = None,
    ) -> ReciboHonorarioInspectorMensual:
        """
        Create a new ReciboHonorarioInspectorMensual (always creates, never reuses).

        Args:
            inspector_id: FK to Inspector.
            periodo: Año del periodo (int).
            mes: Mes del periodo (int, 1-12).
            escala_id: FK to EscalaDescuentoInspector.
            sub_total: Subtotal for the month.
            descuento: Discount amount.
            honorarios: Net honorarios to pay.
            tasa_descuento: Frozen discount rate used (e.g. 0.20).
            inspector_operacion_id: Optional FK to InspectorOperacion (derived from selected items).

        Returns:
            Newly created ReciboHonorarioInspectorMensual instance.
        """
        return ReciboHonorarioInspectorMensual.objects.create(
            inspector_id=inspector_id,
            periodo=periodo,
            mes=mes,
            escala_descuento_id=escala_id,
            sub_total=sub_total,
            descuento=descuento,
            honorarios=honorarios,
            tasa_descuento=tasa_descuento,
            inspector_operacion_id=inspector_operacion_id,
        )

    def crear_detalle_honorario(
        self,
        recibo_mensual_id: int | str,
        liquidacion_categoria_visitas_id: int | str,
        inspecciones_liquidadas: int,
        costo_por_inspeccion: Decimal,
        monto_contribuido: Decimal,
        escala_descuento_id: int | str | None = None,
        importe_bruto: Decimal | None = None,
        inspecciones_programadas: int | None = None,
        inspecciones_pagadas_hasta_mes_anterior: int | None = None,
        saldo_restante: Decimal | None = None,
        sub_total: Decimal | None = None,
        descuento: Decimal | None = None,
        honorarios: Decimal | None = None,
        tasa_descuento: Decimal | None = None,
    ) -> DetalleHonorarioInspector:
        """
        Create a DetalleHonorarioInspector record with frozen per-item values.

        All math fields are frozen at creation time so the header can sum them
        without recalculating.

        Args:
            recibo_mensual_id: FK to ReciboHonorarioInspectorMensual.
            liquidacion_categoria_visitas_id: FK to LiquidacionPorCategoriaVisitas.
            inspecciones_liquidadas: Number of inspections liquidated in this detail.
            costo_por_inspeccion: Cost per inspection for this liquidacion.
            monto_contribuido: Monetary contribution from this liquidacion.
            escala_descuento_id: FK to EscalaDescuentoInspector (frozen reference).
            importe_bruto: BASE RH congelada de la liquidación (frozen reference
                amount). Con fila de continuidad es
                `continuidad.monto_acumulado`; sin fila es
                `liquidacion_general.sub_total` — la MISMA regla que usa el
                listado de candidatas (`resolver_base_rh`).
            inspecciones_programadas: cantidad_visitas from LiquidacionPorCategoriaVisitas.
            inspecciones_pagadas_hasta_mes_anterior: accumulated historical paid inspections.
            saldo_restante: remaining inspections after this quote.
            sub_total: Frozen item subtotal (equals monto_contribuido).
            descuento: Frozen proportional descuento for this item.
            honorarios: Frozen net honorarios for this item (sub_total - descuento).
            tasa_descuento: Frozen discount rate for this item.

        Returns:
            DetalleHonorarioInspector instance.
        """
        escala_descuento = None
        if escala_descuento_id:
            try:
                escala_descuento = EscalaDescuentoInspector.objects.get(
                    id=escala_descuento_id
                )
            except EscalaDescuentoInspector.DoesNotExist:
                pass

        return DetalleHonorarioInspector.objects.create(
            recibo_mensual_id=recibo_mensual_id,
            liquidacion_por_categoria_visitas_id=liquidacion_categoria_visitas_id,
            inspecciones_liquidadas=inspecciones_liquidadas,
            costo_por_inspeccion=costo_por_inspeccion,
            monto_contribuido=monto_contribuido,
            escala_descuento=escala_descuento,
            importe_bruto=importe_bruto,
            inspecciones_programadas=inspecciones_programadas,
            inspecciones_pagadas_hasta_mes_anterior=inspecciones_pagadas_hasta_mes_anterior,
            saldo_restante=saldo_restante,
            sub_total=sub_total,
            descuento=descuento,
            honorarios=honorarios,
            tasa_descuento=tasa_descuento,
        )

    def get_detalles_de_recibo(
        self, recibo_mensual_id: int
    ) -> list[DetalleHonorarioInspector]:
        """
        Get all DetalleHonorarioInspector records for a given ReciboHonorarioInspectorMensual.

        Args:
            recibo_mensual_id: PK of the ReciboHonorarioInspectorMensual.

        Returns:
            List of DetalleHonorarioInspector instances.
        """
        return list(
            DetalleHonorarioInspector.objects.filter(
                recibo_mensual_id=recibo_mensual_id
            )
        )

    # ── RH Inspector Mensual — Reconciliación (PATCH) ────────────────────────────

    def actualizar_detalle_honorario_inspector(
        self,
        detalle_id,
        inspecciones_liquidadas: int,
        costo_por_inspeccion: Decimal,
        monto_contribuido: Decimal,
        escala_descuento_id=None,
        importe_bruto: Decimal | None = None,
        inspecciones_programadas: int | None = None,
        inspecciones_pagadas_hasta_mes_anterior: int | None = None,
        saldo_restante: Decimal | None = None,
        sub_total: Decimal | None = None,
        descuento: Decimal | None = None,
        honorarios: Decimal | None = None,
        tasa_descuento: Decimal | None = None,
    ) -> DetalleHonorarioInspector:
        """
        Actualiza los valores congelados de un DetalleHonorarioInspector existente.

        Solo escribe en la fila del detalle del RH — nunca en la IO, ni en la
        asignación de inspector ni en el ledger de pagos.

        Args:
            detalle_id: PK del DetalleHonorarioInspector.
            inspecciones_liquidadas: Inspecciones liquidadas en este RH.
            costo_por_inspeccion: Costo por inspección.
            monto_contribuido: Monto contribuido.
            escala_descuento_id: FK a EscalaDescuentoInspector (escala congelada).
            importe_bruto: Sub total de la liquidación (referencia congelada).
            inspecciones_programadas: Visitas programadas de la IO.
            inspecciones_pagadas_hasta_mes_anterior: Pagos acumulados previos.
            saldo_restante: Saldo restante tras la liquidación.
            sub_total: Subtotal congelado del item.
            descuento: Descuento congelado del item.
            honorarios: Honorarios congelados del item.
            tasa_descuento: Tasa de descuento congelada.

        Returns:
            DetalleHonorarioInspector actualizado.
        """
        detalle = DetalleHonorarioInspector.objects.filter(id=detalle_id).first()
        if detalle is None:
            raise DetalleHonorarioInspector.DoesNotExist(
                f"DetalleHonorarioInspector '{detalle_id}' no encontrado"
            )

        detalle.inspecciones_liquidadas = inspecciones_liquidadas
        detalle.costo_por_inspeccion = costo_por_inspeccion
        detalle.monto_contribuido = monto_contribuido
        detalle.importe_bruto = importe_bruto
        detalle.inspecciones_programadas = inspecciones_programadas
        detalle.inspecciones_pagadas_hasta_mes_anterior = (
            inspecciones_pagadas_hasta_mes_anterior
        )
        detalle.saldo_restante = saldo_restante
        detalle.sub_total = sub_total
        detalle.descuento = descuento
        detalle.honorarios = honorarios
        detalle.tasa_descuento = tasa_descuento
        if escala_descuento_id is not None:
            detalle.escala_descuento_id = escala_descuento_id
        detalle.save(
            update_fields=[
                "inspecciones_liquidadas",
                "costo_por_inspeccion",
                "monto_contribuido",
                "importe_bruto",
                "inspecciones_programadas",
                "inspecciones_pagadas_hasta_mes_anterior",
                "saldo_restante",
                "sub_total",
                "descuento",
                "honorarios",
                "tasa_descuento",
                "escala_descuento",
                "updated_at",
            ]
        )
        return detalle

    def delete_detalle_honorario_inspector(self, detalle_id) -> None:
        """
        Elimina una fila de DetalleHonorarioInspector (síncronización PATCH).

        Args:
            detalle_id: PK del DetalleHonorarioInspector.
        """
        DetalleHonorarioInspector.objects.filter(id=detalle_id).delete()

    def actualizar_totales_rh_inspector_mensual(
        self,
        rh_id,
        sub_total: Decimal,
        descuento: Decimal,
        honorarios: Decimal,
        tasa_descuento: Decimal | None = None,
    ) -> ReciboHonorarioInspectorMensual:
        """
        Recalcula los totales del ReciboHonorarioInspectorMensual.

        La escala de descuento del recibo NO se modifica: la reconciliación
        usa la escala congelada del propio recibo.

        Args:
            rh_id: PK del ReciboHonorarioInspectorMensual.
            sub_total: Subtotal del mes.
            descuento: Descuento recalculado sobre el conjunto final.
            honorarios: Honorarios netos del mes.
            tasa_descuento: Tasa de descuento congelada aplicada.

        Returns:
            ReciboHonorarioInspectorMensual actualizado.
        """
        rh = ReciboHonorarioInspectorMensual.objects.filter(id=rh_id).first()
        if rh is None:
            raise ReciboHonorarioInspectorMensual.DoesNotExist(
                f"ReciboHonorarioInspectorMensual '{rh_id}' no encontrado"
            )

        rh.sub_total = sub_total
        rh.descuento = descuento
        rh.honorarios = honorarios
        if tasa_descuento is not None:
            rh.tasa_descuento = tasa_descuento
        rh.save(
            update_fields=[
                "sub_total",
                "descuento",
                "honorarios",
                "tasa_descuento",
                "updated_at",
            ]
        )
        return rh

    def delete_registros_pago_por_recibo_mensual(self, rh_id) -> int:
        """
        Elimina las filas del ledger de pagos vinculadas a un RH mensual.

        Solo se borran las filas con ``recibo_mensual_id == rh_id``: los
        registros legacy con FK nula nunca se tocan.

        Args:
            rh_id: PK del ReciboHonorarioInspectorMensual.

        Returns:
            Número de registros eliminados.
        """
        count, _ = RegistroPagoInspector.objects.filter(
            recibo_mensual_id=rh_id
        ).delete()
        return count

    def actualizar_periodo_rh_inspector_mensual(
        self,
        rh_id,
        periodo: int,
        mes: int,
    ) -> ReciboHonorarioInspectorMensual:
        """
        Actualiza el periodo/mes de la cabecera de un RH mensual de inspector.

        La edición de un RH sigue el mismo flujo que la creación: el periodo
        del recibo es editable y se persiste junto con el conjunto final de
        detalles.

        Args:
            rh_id: PK del ReciboHonorarioInspectorMensual.
            periodo: Año del periodo.
            mes: Mes del periodo (1-12).

        Returns:
            ReciboHonorarioInspectorMensual actualizado.
        """
        rh = ReciboHonorarioInspectorMensual.objects.filter(id=rh_id).first()
        if rh is None:
            raise ReciboHonorarioInspectorMensual.DoesNotExist(
                f"ReciboHonorarioInspectorMensual '{rh_id}' no encontrado"
            )

        rh.periodo = periodo
        rh.mes = mes
        rh.save(update_fields=["periodo", "mes", "updated_at"])
        return rh

    def actualizar_inspector_operacion_rh(
        self,
        rh_id,
        inspector_operacion_id,
    ) -> ReciboHonorarioInspectorMensual:
        """
        Asigna (backfill) la operatividad del inspector a un RH mensual.

        Solo se usa cuando el recibo se creó sin operatividad: nunca replaces
        una operatividad ya existente.

        Args:
            rh_id: PK del ReciboHonorarioInspectorMensual.
            inspector_operacion_id: FK a InspectorOperacion.

        Returns:
            ReciboHonorarioInspectorMensual actualizado.
        """
        rh = ReciboHonorarioInspectorMensual.objects.filter(id=rh_id).first()
        if rh is None:
            raise ReciboHonorarioInspectorMensual.DoesNotExist(
                f"ReciboHonorarioInspectorMensual '{rh_id}' no encontrado"
            )

        rh.inspector_operacion_id = inspector_operacion_id
        rh.save(update_fields=["inspector_operacion", "updated_at"])
        return rh

    # ── Inspector Candidatas (RH Mensual) ─────────────────────────────────────────

    def list_liquidaciones_inspector_candidatas(
        self,
        inspector_id: int,
        periodo: int | None = None,
        mes: int | None = None,
        fecha_inicio: str | None = None,
        fecha_fin: str | None = None,
    ) -> list[dict]:
        """
        Get candidatas (LiquidacionInspector with remaining saldo) for an inspector.

        For each LiquidacionInspector assigned to the inspector:
        - Get LiquidacionPorCategoriaVisitas.cantidad_visitas (programadas)
        - Get accumulated RegistroPagoInspector for all periods strictly before
          the requested (periodo, mes) tuple, or all periods if no periodo is supplied
        - Calculate saldo_disponible = programadas - pagadas_acumuladas
        - Return only those with saldo_disponible > 0

        Args:
            inspector_id: PK of the Inspector.
            periodo: Optional year (int, e.g. 2026).
                If provided with mes, accumulates inspections paid in ALL periods
                strictly before this (periodo, mes). If None, accumulates all.
            mes: Optional month (int, 1-12). Requires periodo to be set.
            fecha_inicio: Optional filter — fecha_registro >= fecha_inicio (inclusive).
            fecha_fin: Optional filter — fecha_registro <= fecha_fin (inclusive).

        Returns:
            List of dicts with all fields needed for InspectorCandidataItemResult.
        """
        # Get all LiquidacionInspector records for this inspector
        liquidaciones_inspector = LiquidacionInspector.objects.filter(
            inspector_id=inspector_id
        ).select_related(
            "liquidacion__liquidacion_general",
            "liquidacion__liquidacion_general__proyecto",
            "liquidacion__liquidacion_general__municipalidad",
            "inspector__perfil_ingeniero",
            "especialidad_revision",
        ).prefetch_related(
            # Fila de continuidad de la IO (si existe): evita N+1 al resolver
            # la base RH condicional.
            Prefetch("liquidacion__continuidad"),
        )

        # Apply date range filter on LiquidacionGeneral.fecha_registro
        if fecha_inicio:
            liquidaciones_inspector = liquidaciones_inspector.filter(
                liquidacion__liquidacion_general__fecha_registro__date__gte=fecha_inicio
            )
        if fecha_fin:
            liquidaciones_inspector = liquidaciones_inspector.filter(
                liquidacion__liquidacion_general__fecha_registro__date__lte=fecha_fin
            )

        candidates = []
        for li in liquidaciones_inspector:
            lcv = li.liquidacion
            lg = lcv.liquidacion_general

            # Skip if no liquidacion_general
            if not lg:
                continue

            # Get cantidad_visitas (programadas)
            programadas = lcv.cantidad_visitas or 0
            if programadas <= 0:
                continue

            # Get accumulated inspecciones_pagadas:
            # - If periodo and mes are provided: all RegistroPagoInspector with
            #   (periodo < periodo) OR (periodo == periodo AND mes <= mes)
            #   i.e., includes current period to prevent over-requesting when a
            #   RegistroPagoInspector already exists for this period.
            # - If only periodo (no mes): all RegistroPagoInspector with periodo <= periodo
            # - If no periodo: sum ALL periods (historical total)
            from django.db.models import Q

            registro_qs = RegistroPagoInspector.objects.filter(
                liquidacion_por_categoria_visitas_id=lcv.id,
            )
            if periodo is not None and mes is not None:
                registro_qs = registro_qs.filter(
                    Q(periodo__lt=periodo) | Q(periodo=periodo, mes__lte=mes)
                )
            elif periodo is not None:
                registro_qs = registro_qs.filter(periodo__lte=periodo)
            pagadas = sum(r.inspecciones_pagadas for r in registro_qs)

            saldo = programadas - pagadas
            # Only include if saldo > 0
            if saldo <= 0:
                continue

            # Calculate costo_por_inspeccion
            # BASE RH condicional (misma regla que la cotización del RH):
            # con continuidad → `continuidad.monto_acumulado`; sin continuidad →
            # `liquidacion_general.sub_total` (comportamiento vigente).
            base_rh = LiquidacionContinuidadVisitasCoreService.resolver_base_rh(lcv, lg)
            from decimal import Decimal

            TWO_PLACES = Decimal("0.01")
            costo_por_inspeccion = (
                base_rh / Decimal(programadas)
            ).quantize(TWO_PLACES, rounding="ROUND_HALF_UP")

            perfil = li.inspector.perfil_ingeniero
            # Get nombre_propietario from LiquidacionGeneral.proyecto
            nombre_propietario = ""
            if lg.proyecto:
                nombre_propietario = lg.proyecto.nombre_propietario or ""
            candidates.append(
                {
                    "liquidacion_inspector_id": str(li.id),
                    "liquidacion_categoria_visitas_id": str(lcv.id),
                    "liquidacion_general_id": str(lg.id),
                    "expediente": lg.expediente or "",
                    "numero_revision": lg.numero_revision or 1,
                    "fecha_registro": (
                        lg.fecha_registro.isoformat() if lg.fecha_registro else ""
                    ),
                    "inspector_nombre": (perfil.nombre_completo if perfil else ""),
                    "inspector_cip": perfil.cip if perfil else "",
                    "inspector_dni": perfil.dni if perfil else "",
                    "especialidad_nombre": (
                        li.especialidad_revision.nombre
                        if li.especialidad_revision
                        else ""
                    ),
                    "nombre_propietario": nombre_propietario,
                    "cantidad_visitas": programadas,
                    "inspecciones_pagadas": pagadas,
                    "saldo_disponible": saldo,
                    "costo_por_inspeccion": costo_por_inspeccion,
                    "total_liquidacion": base_rh,
                    "sub_total_liquidacion": base_rh,
                }
            )

        return candidates

    def list_liquidaciones_inspector_candidatas_paginated(
        self,
        inspector_id: int,
        page: int,
        page_size: int,
        expediente: str | None = None,
        numero: int | None = None,
        propietario: str | None = None,
        direccion: str | None = None,
        comprobante_serie: str | None = None,
        comprobante_numero: str | None = None,
        documento: str | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        fecha_inicio: str | None = None,
        fecha_fin: str | None = None,
    ) -> tuple[list[dict], int]:
        """
        Get paginated candidatas (LiquidacionInspector with remaining saldo) for an inspector.

        Applies all filters at DB level before counting and slicing.
        Batch-fetches RegistroPagoInspector for the page to avoid N+1.

        Filter semantics:
        - expediente: icontains over LiquidacionGeneral.expediente
        - numero: exact match over LiquidacionPorCategoriaVisitas.numero (IO-specific number)
        - propietario: icontains over LiquidacionGeneral.proyecto.nombre_propietario
        - direccion: icontains over LiquidacionGeneral.proyecto.direccion

        Args:
            inspector_id: PK of the Inspector.
            page: Page number (1-indexed).
            page_size: Elements per page.
            expediente: Optional filter — LiquidacionGeneral.expediente icontains.
            numero: Optional filter — LiquidacionPorCategoriaVisitas.numero exact match.
            propietario: Optional filter — proyecto.nombre_propietario icontains.
            direccion: Optional filter — proyecto.direccion icontains.
            periodo: Optional year (int, e.g. 2026).
            mes: Optional month (int, 1-12). Requires periodo to be set.
            fecha_inicio: Optional filter — fecha_registro >= fecha_inicio (inclusive).
            fecha_fin: Optional filter — fecha_registro <= fecha_fin (inclusive).

        Returns:
            Tuple of (list of dicts for the page, total count before filtering).
        """
        from decimal import Decimal
        from django.db.models import Q, Sum

        qs = LiquidacionInspector.objects.filter(
            inspector_id=inspector_id
        ).select_related(
            "liquidacion__liquidacion_general",
            "liquidacion__liquidacion_general__proyecto",
            "liquidacion__liquidacion_general__municipalidad",
            "inspector__perfil_ingeniero",
            "especialidad_revision",
        ).prefetch_related(
            # Fila de continuidad de la IO (si existe): evita N+1 al resolver
            # la base RH condicional.
            Prefetch("liquidacion__continuidad"),
        )

        # Apply date range filter on LiquidacionGeneral.fecha_registro
        if fecha_inicio:
            qs = qs.filter(
                liquidacion__liquidacion_general__fecha_registro__date__gte=fecha_inicio
            )
        if fecha_fin:
            qs = qs.filter(
                liquidacion__liquidacion_general__fecha_registro__date__lte=fecha_fin
            )

        # Apply expediente filter (LiquidacionGeneral.expediente icontains)
        if expediente:
            qs = qs.filter(
                liquidacion__liquidacion_general__expediente__icontains=expediente
            )

        # Apply numero filter (LiquidacionInspeccionObra.numero exact match via
        # liquidacion_general__inspeccion_obra)
        if numero is not None:
            qs = qs.filter(
                liquidacion__liquidacion_general__inspeccion_obra__numero=numero
            )

        # Apply propietario filter (proyecto.nombre_propietario icontains)
        if propietario:
            qs = qs.filter(
                liquidacion__liquidacion_general__proyecto__nombre_propietario__icontains=propietario
            )

        # Apply direccion filter (proyecto.direccion icontains)
        if direccion:
            qs = qs.filter(
                liquidacion__liquidacion_general__proyecto__direccion__icontains=direccion
            )

        comprobante_activo = LiquidacionComprobante.objects.filter(
            liquidacion_general_id=OuterRef("liquidacion__liquidacion_general_id"),
            activo=True,
        )
        if comprobante_serie:
            qs = qs.filter(
                Exists(comprobante_activo.filter(serie__icontains=comprobante_serie))
            )
        if comprobante_numero:
            qs = qs.filter(
                Exists(comprobante_activo.filter(numero__icontains=comprobante_numero))
            )
        if documento:
            qs = qs.filter(
                liquidacion__liquidacion_general__proyecto__entidad_numero_documento__icontains=documento
            )

        # Build the registro filter for saldo computation
        registro_filter = Q()
        if periodo is not None and mes is not None:
            registro_filter = Q(periodo__lt=periodo) | Q(periodo=periodo, mes__lte=mes)
        elif periodo is not None:
            registro_filter = Q(periodo__lte=periodo)

        # Total count before saldo filtering and slicing
        total = qs.count()

        # Slice for pagination
        offset = (page - 1) * page_size
        sliced_qs = qs[offset : offset + page_size]

        # Collect lcv IDs for batch preload of RegistroPagoInspector
        lcv_ids = [li.liquidacion_id for li in sliced_qs]

        # Batch fetch all RegistroPagoInspector for the page's lcv IDs
        registro_map: dict[int, int] = {}
        if lcv_ids:
            registro_qs = RegistroPagoInspector.objects.filter(
                liquidacion_por_categoria_visitas_id__in=lcv_ids,
            )
            if registro_filter:
                registro_qs = registro_qs.filter(registro_filter)

            # Aggregate pagadas per lcv_id
            agg = registro_qs.values("liquidacion_por_categoria_visitas_id").annotate(
                total_pagadas=Sum("inspecciones_pagadas")
            )
            registro_map = {
                r["liquidacion_por_categoria_visitas_id"]: r["total_pagadas"] or 0
                for r in agg
            }

        # Build candidate dicts for the page
        candidates = []
        for li in sliced_qs:
            lcv = li.liquidacion
            lg = lcv.liquidacion_general

            if not lg:
                continue

            programadas = lcv.cantidad_visitas or 0
            if programadas <= 0:
                continue

            pagadas = registro_map.get(lcv.id, 0)
            saldo = programadas - pagadas
            if saldo <= 0:
                continue

            TWO_PLACES = Decimal("0.01")
            # BASE RH condicional (misma regla que la cotización del RH):
            # con continuidad → `continuidad.monto_acumulado`; sin continuidad →
            # `liquidacion_general.sub_total` (comportamiento vigente).
            base_rh = LiquidacionContinuidadVisitasCoreService.resolver_base_rh(lcv, lg)
            costo_por_inspeccion = (
                base_rh / Decimal(programadas)
            ).quantize(TWO_PLACES, rounding="ROUND_HALF_UP")

            perfil = li.inspector.perfil_ingeniero
            nombre_propietario = ""
            if lg.proyecto:
                nombre_propietario = lg.proyecto.nombre_propietario or ""

            candidates.append(
                {
                    "liquidacion_inspector_id": str(li.id),
                    "liquidacion_categoria_visitas_id": str(lcv.id),
                    "liquidacion_general_id": str(lg.id),
                    "expediente": lg.expediente or "",
                    "numero_revision": lg.numero_revision or 1,
                    "fecha_registro": (
                        lg.fecha_registro.isoformat() if lg.fecha_registro else ""
                    ),
                    "inspector_nombre": (perfil.nombre_completo if perfil else ""),
                    "inspector_cip": perfil.cip if perfil else "",
                    "inspector_dni": perfil.dni if perfil else "",
                    "especialidad_nombre": (
                        li.especialidad_revision.nombre
                        if li.especialidad_revision
                        else ""
                    ),
                    "nombre_propietario": nombre_propietario,
                    "cantidad_visitas": programadas,
                    "inspecciones_pagadas": pagadas,
                    "saldo_disponible": saldo,
                    "costo_por_inspeccion": costo_por_inspeccion,
                    "total_liquidacion": base_rh,
                    "sub_total_liquidacion": base_rh,
                }
            )

        return candidates, total

    # ── RH Delegado Mensual ───────────────────────────────────────────────────────

    def get_delegado_by_cip(self, cip: str) -> Optional[Delegado]:
        """
        Get a Delegado by CIP from the related perfil_ingeniero.

        Args:
            cip: CIP code from the engineer's profile.

        Returns:
            Delegado instance or None if not found.
        """
        return (
            Delegado.objects.select_related("perfil_ingeniero")
            .filter(perfil_ingeniero__cip=cip)
            .first()
        )

    def get_delegado_operacion_by_id(
        self,
        operacion_id: uuid.UUID,
    ) -> Optional[DelegadoOperacion]:
        """
        Get a DelegadoOperacion by UUID.

        Args:
            operacion_id: UUID of the DelegadoOperacion.

        Returns:
            DelegadoOperacion instance or None if not found.
        """
        return DelegadoOperacion.objects.filter(id=operacion_id).first()

    def get_liquidacion_delegado_por_expediente(
        self,
        liquidacion_general_id: int,
        delegado_id: int,
    ) -> Optional[LiquidacionDelegado]:
        """
        Get a LiquidacionDelegado for a specific (liquidacion_general, delegado) pair.

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.
            delegado_id: PK of the Delegado.

        Returns:
            LiquidacionDelegado instance or None if not found.
        """
        return LiquidacionDelegado.objects.filter(
            liquidacion_id=liquidacion_general_id,
            delegado_id=delegado_id,
        ).first()

    def get_imp_bruto_delegado(
        self,
        liquidacion_general_id: int,
        especialidad_revision_id: int,
    ) -> Optional[Decimal]:
        """
        Get the imp_bruto from LiquidacionPorcentajeObraDetalle matching
        the given liquidacion_general and especialidad_revision.

        DEPRECATED: Returns only the subtotal for backward compatibility.
        New callers should use get_importes_po_detalle() which returns
        the full breakdown (importe_parcial, ajuste_redondeo, subtotal).

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.
            especialidad_revision_id: PK of the EspecialidadRevision.

        Returns:
            Decimal imp_bruto (subtotal) or None if no matching detail found.
        """
        detalle = LiquidacionPorcentajeObraDetalle.objects.filter(
            liquidacion_porcentaje__liquidacion_general_id=liquidacion_general_id,
            especialidad_id=especialidad_revision_id,
        ).first()
        if detalle:
            return Decimal(str(detalle.subtotal))
        return None

    def get_importes_po_detalle(
        self,
        liquidacion_general_id: int,
        especialidad_revision_id: int,
    ) -> tuple[Decimal, Decimal, Decimal] | None:
        """
        Get the full importe breakdown from LiquidacionPorcentajeObraDetalle.

        Returns a 3-tuple:
            (importe_parcial, ajuste_redondeo, subtotal)

        Safe fallbacks when fields are NULL (same semantics as the
        ``backfill_redondeo_fase1`` management command):
            - importe_parcial defaults to the detail ``subtotal``
              (the backfill sets ``importe_parcial = subtotal``)
            - ajuste_redondeo defaults to Decimal("0.00")
            - subtotal defaults to Decimal("0.00")

        Explicit non-NULL values are ALWAYS preserved, including an explicit
        zero. Falling back to Decimal("0.00") for ``importe_parcial`` would zero
        the taxable base while keeping the subtotal, pushing the whole amount
        into Renta CIP by subtraction.

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.
            especialidad_revision_id: PK of the EspecialidadRevision.

        Returns:
            Tuple (importe_parcial, ajuste_redondeo, subtotal) as Decimals,
            or None if no matching detail found.
        """
        detalle = LiquidacionPorcentajeObraDetalle.objects.filter(
            liquidacion_porcentaje__liquidacion_general_id=liquidacion_general_id,
            especialidad_id=especialidad_revision_id,
        ).first()
        if not detalle:
            return None

        # subtotal is the authoritative amount per specialty (importe_total was redundant with subtotal).
        subtotal_item = Decimal(str(detalle.subtotal))
        # Fallback aligned with `backfill_redondeo_fase1`: when `importe_parcial` is
        # NULL the theoretical base is the detail `subtotal` (not zero). An explicit
        # value — including an explicit zero — is always preserved.
        importe_parcial = (
            Decimal(str(detalle.importe_parcial))
            if detalle.importe_parcial is not None
            else subtotal_item
        )
        ajuste_redondeo = (
            Decimal(str(detalle.ajuste_redondeo))
            if detalle.ajuste_redondeo is not None
            else Decimal("0.00")
        )

        return (importe_parcial, ajuste_redondeo, subtotal_item)

    def crear_rh_delegado_mensual(
        self,
        delegado_id: int | str,
        periodo: int,
        mes: int,
        sub_total: Decimal,
        renta_cip: Decimal,
        aporte_codemu: Decimal,
        fondo_comun: Decimal,
        neto_honorario: Decimal,
        delegado_operacion_id: str | None = None,
        tasa_delegado_id: int | str | None = None,
    ) -> ReciboHonorarioDelegadoMensual:
        """
        Create a new ReciboHonorarioDelegadoMensual record.

        Always creates a new record — callers are responsible for ensuring
        no duplicate RH headers are created for the same delegation if that
        is not desired.

        Args:
            delegado_id: FK to Delegado.
            periodo: Año del periodo (int, ej. 2026).
            mes: Mes del periodo (int, 1-12).
            sub_total: Subtotal for the month (sum of frozen detail subtotal values).
            renta_cip: 25% of sub_total + suma_ajustes_redondeo (frozen).
            aporte_codemu: 5% of sub_total (frozen).
            fondo_comun: 10% of sub_total (frozen).
            neto_honorario: Net honorarios to pay (frozen from details).
            delegado_operacion_id: Optional FK to DelegadoOperacion.
            tasa_delegado_id: Optional FK to TasaDelegado (frozen reference).

        Returns:
            Newly created ReciboHonorarioDelegadoMensual instance.
        """
        if delegado_operacion_id:
            # Set required FK fields so the record does not violate NOT NULL constraint.
            # The flujo already validated that the DelegadoOperacion belongs to this delegado,
            # but we look it up here to get the exact Delegado id for the record.
            try:
                delegacion = DelegadoOperacion.objects.get(id=delegado_operacion_id)
                efectivo_delegado_id = delegacion.delegado_id
            except DelegadoOperacion.DoesNotExist:
                # Fall back to passed delegado_id if the lookup fails
                efectivo_delegado_id = (
                    int(delegado_id) if isinstance(delegado_id, str) else delegado_id
                )
            return ReciboHonorarioDelegadoMensual.objects.create(
                delegado_operacion_id=delegado_operacion_id,
                delegado_id=efectivo_delegado_id,
                periodo=periodo,
                mes=mes,
                sub_total=sub_total,
                renta_cip=renta_cip,
                aporte_codemu=aporte_codemu,
                fondo_comun=fondo_comun,
                neto_honorario=neto_honorario,
                tasa_delegado_id=tasa_delegado_id,
            )
        else:
            return ReciboHonorarioDelegadoMensual.objects.create(
                delegado_id=(
                    int(delegado_id) if isinstance(delegado_id, str) else delegado_id
                ),
                periodo=periodo,
                mes=mes,
                sub_total=sub_total,
                renta_cip=renta_cip,
                aporte_codemu=aporte_codemu,
                fondo_comun=fondo_comun,
                neto_honorario=neto_honorario,
                tasa_delegado_id=tasa_delegado_id,
            )

    def crear_liquidacion_delegado(
        self,
        liquidacion_id,
        delegado_id,
        especialidad_revision_id,
        numero_rh: str | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        dictamen_revision: str | None = None,
        fecha_presentacion=None,
        fecha_revision=None,
        delegado_operacion_id: str | None = None,
        creado_por_rh: bool = True,
    ) -> tuple["LiquidacionDelegado", bool]:
        """
        Create or retrieve a LiquidacionDelegado assignment.

        Used by RHDelegadoMensualCrearFlujo when processing candidatas —
        creates the assignment that did not exist before.
        Uses get-or-create-then-update to support re-cálculo (re-running crear)
        AND to backfill delegado_operacion_id on existing records that lack it.

        Provenance (``creado_por_rh``) is only stamped on rows created here.
        Pre-existing assignments keep their provenance untouched: historical or
        manually created assignments must be retained when an RH is removed.

        Args:
            liquidacion_id: FK to LiquidacionGeneral.
            delegado_id: FK to Delegado.
            especialidad_revision_id: FK to EspecialidadRevision.
            numero_rh: Optional número de orden/RH.
            periodo: Optional año (PositiveSmallInteger).
            mes: Optional mes (1-12).
            dictamen_revision: Optional dictamen.
            fecha_presentacion: Optional date.
            fecha_revision: Optional date.
            delegado_operacion_id: Optional FK to DelegadoOperacion — backfilled
                on existing records that don't yet have it set.
            creado_por_rh: Provenance flag applied ONLY when the row is created
                by this call (default True for the RH workflow).

        Returns:
            Tuple of (LiquidacionDelegado, created: bool).
        """
        defaults = {
            "numero_rh": numero_rh,
            "periodo": periodo,
            "mes": mes,
            "dictamen_revision": dictamen_revision,
            "fecha_presentacion": fecha_presentacion,
            "fecha_revision": fecha_revision,
        }
        created = False
        # Try to get existing record first
        existing = LiquidacionDelegado.objects.filter(
            liquidacion_id=liquidacion_id,
            delegado_id=delegado_id,
            especialidad_revision_id=especialidad_revision_id,
        ).first()

        if existing is None:
            # Create new with all fields including delegado_operacion_id
            if delegado_operacion_id:
                defaults["delegado_operacion_id"] = delegado_operacion_id
            obj = LiquidacionDelegado.objects.create(
                liquidacion_id=liquidacion_id,
                delegado_id=delegado_id,
                especialidad_revision_id=especialidad_revision_id,
                creado_por_rh=creado_por_rh,
                **defaults,
            )
            created = True
        else:
            # Existing record found — update non-key fields and backfill
            # delegado_operacion_id if provided and missing
            obj = existing
            for field, value in defaults.items():
                setattr(obj, field, value)
            if delegado_operacion_id and obj.delegado_operacion_id is None:
                obj.delegado_operacion_id = delegado_operacion_id
            obj.save(
                update_fields=list(defaults.keys())
                + (
                    ["delegado_operacion_id"]
                    if delegado_operacion_id and obj.delegado_operacion_id is not None
                    else []
                )
            )

        return obj, created

    def get_liquidacion_delegado_por_ids(
        self,
        liquidacion_general_id: int,
        delegado_id: int,
        especialidad_revision_id: int,
    ) -> Optional[LiquidacionDelegado]:
        """
        Get a LiquidacionDelegado by (liquidacion_general, delegado, especialidad).

        Used after creation to retrieve the newly minted LiquidacionDelegado.id
        for building DetalleHonorarioDelegado.

        Args:
            liquidacion_general_id: PK of the LiquidacionGeneral.
            delegado_id: PK of the Delegado.
            especialidad_revision_id: PK of the EspecialidadRevision.

        Returns:
            LiquidacionDelegado instance or None.
        """
        return LiquidacionDelegado.objects.filter(
            liquidacion_id=liquidacion_general_id,
            delegado_id=delegado_id,
            especialidad_revision_id=especialidad_revision_id,
        ).first()

    def crear_detalle_honorario_delegado(
        self,
        recibo_mensual_id: int | str,
        liquidacion_delegado_id: int | str,
        imp_bruto: Decimal,
        sub_total: Decimal | None = None,
        renta_cip: Decimal | None = None,
        aporte_codemu: Decimal | None = None,
        fondo_comun: Decimal | None = None,
        neto_honorario: Decimal | None = None,
        tasa_delegado_id: int | str | None = None,
    ) -> DetalleHonorarioDelegado:
        """
        Create a DetalleHonorarioDelegado record with frozen per-item values.

        All tax fields and the tasa_delegado FK are frozen at creation time
        so the header can sum them without recalculating.

        Args:
            recibo_mensual_id: FK to ReciboHonorarioDelegadoMensual.
            liquidacion_delegado_id: FK to LiquidacionDelegado.
            imp_bruto: Importe bruto (subtotal from LiquidacionPorcentajeObraDetalle).
            sub_total: Frozen subtotal for this detail.
            renta_cip: Frozen renta_cip for this detail.
            aporte_codemu: Frozen aporte_codemu for this detail.
            fondo_comun: Frozen fondo_comun for this detail.
            neto_honorario: Frozen neto_honorario for this detail.
            tasa_delegado_id: Optional FK to TasaDelegado (frozen reference).

        Returns:
            DetalleHonorarioDelegado instance.
        """
        return DetalleHonorarioDelegado.objects.create(
            recibo_mensual_id=recibo_mensual_id,
            liquidacion_delegado_id=liquidacion_delegado_id,
            imp_bruto=imp_bruto,
            sub_total=sub_total,
            renta_cip=renta_cip,
            aporte_codemu=aporte_codemu,
            fondo_comun=fondo_comun,
            neto_honorario=neto_honorario,
            tasa_delegado_id=tasa_delegado_id,
        )

    def delete_detalles_honorario_delegado(
        self,
        recibo_mensual_id: int,
    ) -> int:
        """
        Delete all DetalleHonorarioDelegado records for a given ReciboHonorarioDelegadoMensual.

        Args:
            recibo_mensual_id: PK of the ReciboHonorarioDelegadoMensual.

        Returns:
            Number of records deleted.
        """
        count, _ = DetalleHonorarioDelegado.objects.filter(
            recibo_mensual_id=recibo_mensual_id
        ).delete()
        return count

    # ── RH Delegado Mensual — Reconciliación (PATCH) ─────────────────────────────

    def obtener_o_crear_asignacion_delegado(
        self,
        liquidacion_id,
        delegado_id,
        especialidad_revision_id,
        delegado_operacion_id=None,
        numero_rh: str | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        dictamen_revision: str | None = None,
        fecha_presentacion=None,
        fecha_revision=None,
    ) -> tuple["LiquidacionDelegado", bool]:
        """
        Obtiene (o crea) la asignación RH de una liquidación sin mutar metadatos.

        A diferencia de ``crear_liquidacion_delegado`` (flujo de creación, que
        actualiza los campos no clave de la asignación existente), este método
        NO toca la metadata compartida de una asignación ya creada: si la
        asignación existe se devuelve intacta.

        Solo al CREAR una asignación nueva se aplican los valores de metadata
        como valores iniciales.

        Args:
            liquidacion_id: FK to LiquidacionGeneral.
            delegado_id: FK to Delegado.
            especialidad_revision_id: FK to EspecialidadRevision.
            delegado_operacion_id: Optional FK to DelegadoOperacion (solo al crear).
            numero_rh: Metadata inicial (solo al crear).
            periodo: Metadata inicial (solo al crear).
            mes: Metadata inicial (solo al crear).
            dictamen_revision: Metadata inicial (solo al crear).
            fecha_presentacion: Metadata inicial (solo al crear).
            fecha_revision: Metadata inicial (solo al crear).

        Returns:
            Tuple (LiquidacionDelegado, created: bool).
        """
        existing = LiquidacionDelegado.objects.filter(
            liquidacion_id=liquidacion_id,
            delegado_id=delegado_id,
            especialidad_revision_id=especialidad_revision_id,
        ).first()

        if existing is not None:
            # Asignación compartida: se devuelve intacta (sin tocar metadata).
            return existing, False

        obj = LiquidacionDelegado.objects.create(
            liquidacion_id=liquidacion_id,
            delegado_id=delegado_id,
            especialidad_revision_id=especialidad_revision_id,
            delegado_operacion_id=delegado_operacion_id,
            numero_rh=numero_rh,
            periodo=periodo,
            mes=mes,
            dictamen_revision=dictamen_revision,
            fecha_presentacion=fecha_presentacion,
            fecha_revision=fecha_revision,
            creado_por_rh=True,
        )
        return obj, True

    def actualizar_detalle_honorario_delegado(
        self,
        detalle_id,
        imp_bruto: Decimal,
        sub_total: Decimal | None = None,
        renta_cip: Decimal | None = None,
        aporte_codemu: Decimal | None = None,
        fondo_comun: Decimal | None = None,
        neto_honorario: Decimal | None = None,
        tasa_delegado_id=None,
    ) -> DetalleHonorarioDelegado:
        """
        Actualiza los valores congelados de un DetalleHonorarioDelegado existente.

        Solo escribe en la fila del detalle del RH — nunca en la asignación
        (LiquidacionDelegado) ni en sus metadatos compartidos.

        Args:
            detalle_id: PK del DetalleHonorarioDelegado.
            imp_bruto: Importe bruto recalculado.
            sub_total: Subtotal congelado del item.
            renta_cip: Renta CIP congelada.
            aporte_codemu: Aporte CODEMU congelado.
            fondo_comun: Fondo Común congelado.
            neto_honorario: Neto de honorarios congelado.
            tasa_delegado_id: FK a TasaDelegado (tasa congelada del recibo).

        Returns:
            DetalleHonorarioDelegado actualizado.
        """
        detalle = DetalleHonorarioDelegado.objects.filter(id=detalle_id).first()
        if detalle is None:
            raise DetalleHonorarioDelegado.DoesNotExist(
                f"DetalleHonorarioDelegado '{detalle_id}' no encontrado"
            )

        detalle.imp_bruto = imp_bruto
        detalle.sub_total = sub_total
        detalle.renta_cip = renta_cip
        detalle.aporte_codemu = aporte_codemu
        detalle.fondo_comun = fondo_comun
        detalle.neto_honorario = neto_honorario
        if tasa_delegado_id is not None:
            detalle.tasa_delegado_id = tasa_delegado_id
        detalle.save(
            update_fields=[
                "imp_bruto",
                "sub_total",
                "renta_cip",
                "aporte_codemu",
                "fondo_comun",
                "neto_honorario",
                "tasa_delegado",
                "updated_at",
            ]
        )
        return detalle

    def delete_detalle_honorario_delegado(self, detalle_id) -> None:
        """
        Elimina una fila de DetalleHonorarioDelegado (síncronización PATCH).

        Args:
            detalle_id: PK del DetalleHonorarioDelegado.
        """
        DetalleHonorarioDelegado.objects.filter(id=detalle_id).delete()

    def actualizar_metadata_asignacion_delegado(
        self,
        asignacion_id,
        **cambios,
    ) -> "LiquidacionDelegado":
        """
        Actualiza la metadata editable de una asignación de delegado.

        La metadata (nº RH, periodo, mes, dictamen y fechas) se guarda en la
        asignación, igual que en el flujo de creación. Editar un RH mensual
        reescribe esos mismos valores.

        Solo se escriben los campos recibidos en ``cambios``: los demás
        conservan su valor persistido.

        Args:
            asignacion_id: PK de la LiquidacionDelegado.
            **cambios: Campos de metadata a escribir.

        Returns:
            LiquidacionDelegado actualizada.
        """
        asignacion = LiquidacionDelegado.objects.filter(id=asignacion_id).first()
        if asignacion is None:
            raise LiquidacionDelegado.DoesNotExist(
                f"LiquidacionDelegado '{asignacion_id}' no encontrada"
            )

        if not cambios:
            return asignacion

        campos_permitidos = {
            "numero_rh",
            "periodo",
            "mes",
            "dictamen_revision",
            "fecha_presentacion",
            "fecha_revision",
        }
        aplicables = {
            campo: valor
            for campo, valor in cambios.items()
            if campo in campos_permitidos
        }
        if not aplicables:
            return asignacion

        for campo, valor in aplicables.items():
            setattr(asignacion, campo, valor)
        asignacion.save(update_fields=list(aplicables.keys()) + ["updated_at"])
        return asignacion

    def actualizar_periodo_rh_delegado_mensual(
        self,
        rh_id,
        periodo: int,
        mes: int,
    ) -> ReciboHonorarioDelegadoMensual:
        """
        Actualiza el periodo/mes de la cabecera de un RH mensual de delegado.

        La edición de un RH sigue el mismo flujo que la creación: el periodo
        del recibo es editable y se persiste junto con el conjunto final de
        detalles.

        Args:
            rh_id: PK del ReciboHonorarioDelegadoMensual.
            periodo: Año del periodo.
            mes: Mes del periodo (1-12).

        Returns:
            ReciboHonorarioDelegadoMensual actualizado.
        """
        rh = ReciboHonorarioDelegadoMensual.objects.filter(id=rh_id).first()
        if rh is None:
            raise ReciboHonorarioDelegadoMensual.DoesNotExist(
                f"ReciboHonorarioDelegadoMensual '{rh_id}' no encontrado"
            )

        rh.periodo = periodo
        rh.mes = mes
        rh.save(update_fields=["periodo", "mes", "updated_at"])
        return rh

    def actualizar_totales_rh_delegado_mensual(
        self,
        rh_id,
        sub_total: Decimal,
        renta_cip: Decimal,
        aporte_codemu: Decimal,
        fondo_comun: Decimal,
        neto_honorario: Decimal,
    ) -> ReciboHonorarioDelegadoMensual:
        """
        Recalcula los totales del ReciboHonorarioDelegadoMensual.

        No modifica la identidad del recibo ni la metadata compartida de las
        asignaciones: solo los acumulados del mes.

        Args:
            rh_id: PK del ReciboHonorarioDelegadoMensual.
            sub_total: Subtotal del mes.
            renta_cip: Renta CIP acumulada.
            aporte_codemu: Aporte CODEMU acumulado.
            fondo_comun: Fondo Común acumulado.
            neto_honorario: Neto de honorarios del mes.

        Returns:
            ReciboHonorarioDelegadoMensual actualizado.
        """
        rh = ReciboHonorarioDelegadoMensual.objects.filter(id=rh_id).first()
        if rh is None:
            raise ReciboHonorarioDelegadoMensual.DoesNotExist(
                f"ReciboHonorarioDelegadoMensual '{rh_id}' no encontrado"
            )

        rh.sub_total = sub_total
        rh.renta_cip = renta_cip
        rh.aporte_codemu = aporte_codemu
        rh.fondo_comun = fondo_comun
        rh.neto_honorario = neto_honorario
        rh.save(
            update_fields=[
                "sub_total",
                "renta_cip",
                "aporte_codemu",
                "fondo_comun",
                "neto_honorario",
                "updated_at",
            ]
        )
        return rh

    def list_rh_mensuales_delegados_paginated(
        self,
        page: int,
        page_size: int,
        delegado_cip: str | None = None,
        municipalidad_id: uuid.UUID | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        tipo_liquidacion_codigo: str | None = None,
        sin_paginacion: bool = False,
    ) -> tuple[list[ReciboHonorarioDelegadoMensual], int]:
        """
        List ReciboHonorarioDelegadoMensual records with pagination and optional filter.

        Prefetches detalles + liquidacion_delegado + liquidacion to avoid N+1.

        Args:
            page: 1-indexed page number.
            page_size: Elements per page.
            delegado_cip: Filter by CIP (delegado__perfil_ingeniero__cip).
            municipalidad_id: Filter by delegado_operacion.municipalidad_id.
            periodo: Filter by año (from ReciboHonorarioDelegadoMensual.periodo).
            mes: Filter by mes (from ReciboHonorarioDelegadoMensual.mes).
            tipo_liquidacion_codigo: Filter por el tipo de liquidación de la
                OPERATIVIDAD (delegado_operacion__tipo_liquidacion__codigo).
                El RH maestro no tiene columna de tipo propia.
                Los RH con operatividad NULA (legados) y las operatividades
                wildcard quedan fuera cuando se filtra por un tipo concreto.
            sin_paginacion: When True devuelve el conjunto COMPLETO filtrado en
                una sola respuesta (sin slicing).

        Returns:
            Tuple of (list of ReciboHonorarioDelegadoMensual, total count).
        """
        qs = (
            ReciboHonorarioDelegadoMensual.objects.select_related(
                "delegado__perfil_ingeniero",
                "delegado_operacion__municipalidad",
                "delegado_operacion__tipo_liquidacion",
                "delegado_operacion__especialidad_revision",
            )
            .prefetch_related(
                Prefetch(
                    "detalles",
                    queryset=DetalleHonorarioDelegado.objects.select_related(
                        *_SELECT_RELATED_DETALLE_RH_DELEGADO
                    )
                    .filter(recibo_mensual__isnull=False)
                    .prefetch_related(
                        # Comprobante activo de cada liquidación, TODOS de
                        # golpe en UNA query. Sin esto, _resolve_comprobante_activo
                        # cae al fallback `lg.comprobantes.filter(...).first()`
                        # y dispara una query POR DETALLE (N+1).
                        Prefetch(
                            "liquidacion_delegado__liquidacion__comprobantes",
                            queryset=LiquidacionComprobante.objects.filter(
                                activo=True
                            ).order_by("-fecha_emision", "-id"),
                            to_attr="comprobantes_activos",
                        )
                    ),
                ),
            )
            .order_by("-periodo", "-mes", "-fecha_registro")
        )

        if delegado_cip is not None:
            qs = qs.filter(delegado__perfil_ingeniero__cip=delegado_cip)
        if municipalidad_id is not None:
            qs = qs.filter(delegado_operacion__municipalidad_id=municipalidad_id)
        if periodo is not None:
            qs = qs.filter(periodo=periodo)
        if mes is not None:
            qs = qs.filter(mes=mes)
        if tipo_liquidacion_codigo is not None:
            # El tipo de liquidación del RH vive en su OPERATIVIDAD: el RH
            # maestro no tiene columna de tipo propia.
            qs = qs.filter(
                delegado_operacion__tipo_liquidacion__codigo=tipo_liquidacion_codigo
            )

        total = qs.count()
        if sin_paginacion:
            return list(qs), total
        offset = (page - 1) * page_size
        objects = list(qs[offset : offset + page_size])
        return objects, total

    # ── RH Inspector Mensual Delete ─────────────────────────────────────────────────

    def get_rh_inspector_mensual_by_id(
        self,
        rh_id: int | str,
    ) -> Optional[ReciboHonorarioInspectorMensual]:
        """
        Get a ReciboHonorarioInspectorMensual by its primary key with relations prefetched.

        Args:
            rh_id: PK of the ReciboHonorarioInspectorMensual.

        Returns:
            ReciboHonorarioInspectorMensual instance or None if not found.
        """
        return (
            ReciboHonorarioInspectorMensual.objects.select_related(
                "inspector", "escala_descuento"
            )
            .prefetch_related("detalles")
            .filter(id=rh_id)
            .first()
        )

    def get_latest_rh_inspector_for_inspector(
        self,
        inspector_id: int | str,
    ) -> Optional[ReciboHonorarioInspectorMensual]:
        """
        Get the latest ReciboHonorarioInspectorMensual for a given inspector
        ordered by fecha_registro DESC.

        Args:
            inspector_id: FK to Inspector.

        Returns:
            ReciboHonorarioInspectorMensual instance or None if no receipts exist.
        """
        return (
            ReciboHonorarioInspectorMensual.objects.filter(inspector_id=inspector_id)
            .order_by("-fecha_registro")
            .first()
        )

    def get_registros_pago_by_recibo_mensual(
        self,
        rh_id: int | str,
    ) -> list[RegistroPagoInspector]:
        """
        Get all RegistroPagoInspector records linked to a given ReciboHonorarioInspectorMensual.

        Returns only rows with recibo_mensual_id == rh_id (never returns legacy null-FK rows).

        Args:
            rh_id: PK of the ReciboHonorarioInspectorMensual.

        Returns:
            List of RegistroPagoInspector instances (may be empty).
        """
        return list(RegistroPagoInspector.objects.filter(recibo_mensual_id=rh_id))

    def delete_registro_pago_inspector(
        self,
        registro_id: int | str,
    ) -> None:
        """
        Delete a single RegistroPagoInspector record.

        Args:
            registro_id: PK of the RegistroPagoInspector to delete.
        """
        RegistroPagoInspector.objects.filter(id=registro_id).delete()

    def delete_rh_inspector_mensual(
        self,
        rh_id: int | str,
    ) -> None:
        """
        Delete a ReciboHonorarioInspectorMensual record.

        CASCADE: DetalleHonorarioInspector records are deleted automatically
        by Django's on_delete=CASCADE on the FK from DetalleHonorarioInspector
        to ReciboHonorarioInspectorMensual.

        Args:
            rh_id: PK of the ReciboHonorarioInspectorMensual to delete.
        """
        ReciboHonorarioInspectorMensual.objects.filter(id=rh_id).delete()

    # ── RH Inspector Mensual List Paginated ─────────────────────────────────────

    def list_rh_mensuales_inspectores_paginated(
        self,
        page: int,
        page_size: int,
        inspector_id: int | None = None,
        inspector_cip: str | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        sin_paginacion: bool = False,
    ) -> tuple[list[ReciboHonorarioInspectorMensual], int]:
        """
        List ReciboHonorarioInspectorMensual records with pagination and optional filter.

        Prefetches detalles + liquidacion_por_categoria_visitas + liquidacion_general to avoid N+1.

        Args:
            page: 1-indexed page number.
            page_size: Elements per page.
            inspector_id: Filter by inspector_id.
            inspector_cip: Filter by CIP del inspector.
            periodo: Filter por año del periodo.
            mes: Filter por mes (1-12).

        Returns:
            Tuple of (list of ReciboHonorarioInspectorMensual, total count).
        """
        qs = (
            ReciboHonorarioInspectorMensual.objects.select_related(
                "inspector__perfil_ingeniero", "escala_descuento"
            )
            .prefetch_related(
                Prefetch(
                    "detalles",
                    queryset=DetalleHonorarioInspector.objects.select_related(
                        "liquidacion_por_categoria_visitas__liquidacion_general__proyecto__distrito",
                        "liquidacion_por_categoria_visitas__liquidacion_general__proyecto__distrito__provincia",
                        "liquidacion_por_categoria_visitas__liquidacion_general__inspeccion_obra",
                    ).filter(recibo_mensual__isnull=False),
                ),
                "detalles__liquidacion_por_categoria_visitas__liquidacion_general__comprobantes",
            )
            .order_by("-periodo", "-mes", "-fecha_registro")
        )

        if inspector_id is not None:
            qs = qs.filter(inspector_id=inspector_id)
        if inspector_cip:
            qs = qs.filter(inspector__perfil_ingeniero__cip=inspector_cip)
        if periodo is not None:
            qs = qs.filter(periodo=periodo)
        if mes is not None:
            qs = qs.filter(mes=mes)

        total = qs.count()
        if sin_paginacion:
            return list(qs), total
        offset = (page - 1) * page_size
        objects = list(qs[offset : offset + page_size])
        return objects, total

    # ── RH Delegado Mensual — Detail by ID ────────────────────────────────────────

    def get_rh_delegado_mensual_by_id(
        self, recibo_id: uuid.UUID
    ) -> Optional[ReciboHonorarioDelegadoMensual]:
        """
        Get a single ReciboHonorarioDelegadoMensual by UUID with full prefetch.

        Args:
            recibo_id: UUID of the monthly receipt.

        Returns:
            ReciboHonorarioDelegadoMensual instance or None if not found.
        """
        return (
            ReciboHonorarioDelegadoMensual.objects.select_related(
                "delegado__perfil_ingeniero",
                "delegado_operacion__municipalidad",
                "delegado_operacion__tipo_liquidacion",
                "delegado_operacion__especialidad_revision",
            )
            .prefetch_related(
                Prefetch(
                    "detalles",
                    queryset=DetalleHonorarioDelegado.objects.select_related(
                        "liquidacion_delegado__liquidacion",
                        "liquidacion_delegado__delegado_operacion",
                        # PO wrapper — estrategia_cotizacion / total_explicito.
                        "liquidacion_delegado__liquidacion__liquidacion_porcentaje_obra",
                    ).filter(recibo_mensual__isnull=False),
                ),
            )
            .filter(id=recibo_id)
            .first()
        )

    def get_rh_delegado_mensual_by_keys(
        self,
        delegado_id: int,
        periodo: int,
        mes: int,
    ) -> Optional[ReciboHonorarioDelegadoMensual]:
        """
        Get a single ReciboHonorarioDelegadoMensual by (delegado_id, periodo, mes).

        Returns None if no receipt exists for that combination.

        Args:
            delegado_id: ID of the delegado.
            periodo: Year (e.g. 2026).
            mes: Month (1-12).

        Returns:
            ReciboHonorarioDelegadoMensual instance or None.
        """
        return (
            ReciboHonorarioDelegadoMensual.objects.select_related(
                "delegado__perfil_ingeniero",
                "delegado_operacion__municipalidad",
                "delegado_operacion__tipo_liquidacion",
                "delegado_operacion__especialidad_revision",
            )
            .prefetch_related(
                Prefetch(
                    "detalles",
                    queryset=DetalleHonorarioDelegado.objects.select_related(
                        "liquidacion_delegado__liquidacion",
                        "liquidacion_delegado__delegado_operacion",
                        # PO wrapper — estrategia_cotizacion / total_explicito.
                        "liquidacion_delegado__liquidacion__liquidacion_porcentaje_obra",
                    ).filter(recibo_mensual__isnull=False),
                ),
            )
            .filter(delegado_id=delegado_id, periodo=periodo, mes=mes)
            .first()
        )

    def delete_rh_delegado_mensual(
        self,
        rh_id: int | str,
    ) -> None:
        """
        Delete a ReciboHonorarioDelegadoMensual record.

        CASCADE: DetalleHonorarioDelegado records are deleted automatically
        by Django's on_delete=CASCADE on the FK from DetalleHonorarioDelegado
        to ReciboHonorarioDelegadoMensual.

        LiquidacionDelegado rows are NOT deleted here — the RH lifecycle flow
        performs the provenance-aware cleanup of the assignments (only those
        created by the RH and unreferenced).

        Args:
            rh_id: PK of the ReciboHonorarioDelegadoMensual to delete.
        """
        ReciboHonorarioDelegadoMensual.objects.filter(id=rh_id).delete()

    # ── RH Inspector Mensual — Detail by ID ──────────────────────────────────────

    def get_rh_inspector_mensual_by_id(
        self, recibo_id: uuid.UUID
    ) -> Optional[ReciboHonorarioInspectorMensual]:
        """
        Get a single ReciboHonorarioInspectorMensual by UUID with full prefetch.

        Args:
            recibo_id: UUID of the monthly receipt.

        Returns:
            ReciboHonorarioInspectorMensual instance or None if not found.
        """
        return (
            ReciboHonorarioInspectorMensual.objects.select_related(
                "inspector__perfil_ingeniero", "escala_descuento"
            )
            .prefetch_related(
                Prefetch(
                    "detalles",
                    queryset=DetalleHonorarioInspector.objects.select_related(
                        "liquidacion_por_categoria_visitas__liquidacion_general__proyecto__distrito",
                        "liquidacion_por_categoria_visitas__liquidacion_general__proyecto__distrito__provincia",
                        "liquidacion_por_categoria_visitas__liquidacion_general__inspeccion_obra",
                    ).filter(recibo_mensual__isnull=False),
                ),
                "detalles__liquidacion_por_categoria_visitas__liquidacion_general__comprobantes",
            )
            .filter(id=recibo_id)
            .first()
        )

    def get_rh_inspector_mensual_by_keys(
        self,
        inspector_id: int,
        periodo: int,
        mes: int,
    ) -> Optional[ReciboHonorarioInspectorMensual]:
        """
        Get a single ReciboHonorarioInspectorMensual by (inspector_id, periodo, mes).

        Returns None if no receipt exists for that combination.

        Args:
            inspector_id: ID of the inspector.
            periodo: Year (e.g. 2026).
            mes: Month (1-12).

        Returns:
            ReciboHonorarioInspectorMensual instance or None.
        """
        return (
            ReciboHonorarioInspectorMensual.objects.select_related(
                "inspector__perfil_ingeniero", "escala_descuento"
            )
            .prefetch_related(
                Prefetch(
                    "detalles",
                    queryset=DetalleHonorarioInspector.objects.select_related(
                        "liquidacion_por_categoria_visitas__liquidacion_general__proyecto__distrito",
                        "liquidacion_por_categoria_visitas__liquidacion_general__proyecto__distrito__provincia",
                        "liquidacion_por_categoria_visitas__liquidacion_general__inspeccion_obra",
                    ).filter(recibo_mensual__isnull=False),
                ),
                "detalles__liquidacion_por_categoria_visitas__liquidacion_general__comprobantes",
            )
            .filter(inspector_id=inspector_id, periodo=periodo, mes=mes)
            .first()
        )

    # ── RH Detalle List (flat detail rows, NOT monthly grouped) ────────────────

    def list_detalle_honorario_delegado_paginated(
        self,
        page: int,
        page_size: int,
        delegado_id: uuid.UUID | None = None,
        delegado_cip: str | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        municipalidad_id: uuid.UUID | None = None,
        tipo_liquidacion_codigo: str | None = None,
        numero_liquidacion: int | None = None,
        sin_paginacion: bool = False,
    ) -> tuple[list["DetalleHonorarioDelegado"], int]:
        """
        List DetalleHonorarioDelegado rows directly (flat, ungrouped).

        Queries the detail table directly with optional filters.
        Prefetches: liquidacion_delegado (delegado, liquidacion, especialidad_revision, delegado_operacion).

        Args:
            page: 1-indexed page number.
            page_size: Elements per page.
            sin_paginacion: When True, returns the COMPLETE filtered set in a
                single response (no slicing). Used by the export flows that need
                every matching row at once.
            delegado_id: Filter by delegado_id (from liquidacion_delegado.delegado).
            delegado_cip: Filter by CIP (from liquidacion_delegado.delegado.perfil_ingeniero.cip).
                Takes precedence if both delegado_id and delegado_cip are set.
            periodo: Filter by periodo (from liquidacion_delegado). Optional.
            mes: Filter by mes (from liquidacion_delegado).
            municipalidad_id: Filter by liquidacion_delegado.liquidacion.municipalidad_id (from the Liquidacion).
            tipo_liquidacion_codigo: Filter by liquidacion_delegado.liquidacion.tipo_liquidacion.codigo (from the Liquidacion). REQUIRED.
            numero_liquidacion: Filter by the type-specific numero field. Requires tipo_liquidacion_codigo to resolve the correct relation path.

        Returns:
            Tuple of (list of DetalleHonorarioDelegado, total count).
        """
        # Stable, cheap ordering: period first, then detail creation time.
        # Avoid ordering by type-specific liquidacion numero because it adds heavy joins on large lists.
        NUMERO_PATH_MAP = {
            "EDIFICACION": "liquidacion_delegado__liquidacion__edificaciones__numero",
            "HABILITACION_URBANA": "liquidacion_delegado__liquidacion__habilitacion_urbana__numero",
            "INSPECCION_OBRA": "liquidacion_delegado__liquidacion__inspeccion_obra__numero",
            "MECANICA_SUELOS": "liquidacion_delegado__liquidacion__mecanica_suelos__numero",
            "IMPACTO_VIAL": "liquidacion_delegado__liquidacion__impacto_vial__numero",
            "TALUDES": "liquidacion_delegado__liquidacion__taludes__numero",
        }
        order_fields = [
            "-liquidacion_delegado__periodo",
            "-liquidacion_delegado__mes",
            "-created_at",
            "id",
        ]
        qs = DetalleHonorarioDelegado.objects.select_related(
            "liquidacion_delegado__delegado__perfil_ingeniero",
            "liquidacion_delegado__liquidacion",
            "liquidacion_delegado__especialidad_revision",
            "liquidacion_delegado__liquidacion__municipalidad",
            "liquidacion_delegado__liquidacion__tipo_liquidacion",
        ).order_by(*order_fields)

        if delegado_cip:
            qs = qs.filter(
                liquidacion_delegado__delegado__perfil_ingeniero__cip=delegado_cip
            )
        elif delegado_id is not None:
            qs = qs.filter(liquidacion_delegado__delegado_id=delegado_id)
        if periodo is not None:
            qs = qs.filter(liquidacion_delegado__periodo=periodo)
        if mes is not None:
            qs = qs.filter(liquidacion_delegado__mes=mes)
        if municipalidad_id is not None:
            qs = qs.filter(
                liquidacion_delegado__liquidacion__municipalidad_id=municipalidad_id
            )
        if tipo_liquidacion_codigo is not None:
            qs = qs.filter(
                liquidacion_delegado__liquidacion__tipo_liquidacion__codigo=tipo_liquidacion_codigo
            )

        # Apply numero_liquidacion filter using type-specific path.
        # Requires tipo_liquidacion_codigo to resolve the correct relation.
        if numero_liquidacion is not None and tipo_liquidacion_codigo is not None:
            numero_path = NUMERO_PATH_MAP.get(tipo_liquidacion_codigo)
            if numero_path:
                qs = qs.filter(**{numero_path: numero_liquidacion})

        total = qs.count()
        if sin_paginacion:
            return list(qs), total
        offset = (page - 1) * page_size
        objects = list(qs[offset : offset + page_size])
        return objects, total

    def list_detalle_honorario_inspector_paginated(
        self,
        page: int,
        page_size: int,
        inspector_id: uuid.UUID | None = None,
        inspector_cip: str | None = None,
        periodo: int | None = None,
        mes: int | None = None,
        municipalidad_id: uuid.UUID | None = None,
        numero_liquidacion: int | None = None,
        sin_paginacion: bool = False,
    ) -> tuple[list["DetalleHonorarioInspector"], int]:
        """
        List DetalleHonorarioInspector rows directly (flat, ungrouped).

        Queries the detail table directly with optional filters.
        Prefetches: liquidacion_por_categoria_visitas (liquidacion_general, liquidacion_general__proyecto).

        The inspector FK is on the parent ReciboHonorarioInspectorMensual, not directly
        on DetalleHonorarioInspector. We filter via the parent receipt.

        Args:
            page: 1-indexed page number.
            page_size: Elements per page.
            sin_paginacion: When True, returns the COMPLETE filtered set in a
                single response (no slicing). Used by the export flows that need
                every matching row at once.
            inspector_id: Filter by inspector_id (from parent ReciboHonorarioInspectorMensual).
            inspector_cip: Filter by CIP (from recibo_mensual__inspector__perfil_ingeniero__cip).
                Takes precedence if both inspector_id and inspector_cip are set.
            periodo: Filter by periodo (from parent ReciboHonorarioInspectorMensual).
            mes: Filter by mes (from parent ReciboHonorarioInspectorMensual).
            municipalidad_id: Filter by liquidacion_por_categoria_visitas.liquidacion_general.municipalidad_id.
            numero_liquidacion: Filter by liquidacion_por_categoria_visitas.liquidacion_general.inspeccion_obra.numero.

        Returns:
            Tuple of (list of DetalleHonorarioInspector, total count).
        """
        # Stable, cheap ordering: receipt period first, then detail creation time.
        # Avoid ordering by IO numero because it adds a heavy join on large lists.
        qs = (
            DetalleHonorarioInspector.objects.select_related(
                "liquidacion_por_categoria_visitas__liquidacion_general__proyecto",
                "recibo_mensual__inspector__perfil_ingeniero",
                "liquidacion_por_categoria_visitas__liquidacion_general__municipalidad",
                "liquidacion_por_categoria_visitas__liquidacion_general__tipo_liquidacion",
            )
            .prefetch_related(
                "liquidacion_por_categoria_visitas__inspectores__inspector__perfil_ingeniero",
            )
            .order_by(
                "-recibo_mensual__periodo",
                "-recibo_mensual__mes",
                "-created_at",
                "id",
            )
        )

        if inspector_cip:
            qs = qs.filter(
                Q(recibo_mensual__inspector__perfil_ingeniero__cip=inspector_cip)
                | Q(
                    liquidacion_por_categoria_visitas__inspectores__inspector__perfil_ingeniero__cip=inspector_cip
                )
            ).distinct()
        elif inspector_id is not None:
            qs = qs.filter(
                Q(recibo_mensual__inspector_id=inspector_id)
                | Q(
                    liquidacion_por_categoria_visitas__inspectores__inspector_id=inspector_id
                )
            ).distinct()
        if periodo is not None or mes is not None:
            # El payload muestra el periodo del recibo y, solo si la fila no
            # tiene recibo, el de la asignación. El filtro usa la misma
            # precedencia y aplica año y mes juntos para no combinar el año de
            # un recibo con el mes de otra asignación.
            recibo_match = Q(recibo_mensual__isnull=False)
            asignacion_match = Q(recibo_mensual__isnull=True)
            if periodo is not None:
                recibo_match &= Q(recibo_mensual__periodo=periodo)
                asignacion_match &= Q(
                    liquidacion_por_categoria_visitas__inspectores__periodo=periodo
                )
            if mes is not None:
                recibo_match &= Q(recibo_mensual__mes=mes)
                asignacion_match &= Q(
                    liquidacion_por_categoria_visitas__inspectores__mes=mes
                )
            qs = qs.filter(recibo_match | asignacion_match).distinct()
        if municipalidad_id is not None:
            qs = qs.filter(
                liquidacion_por_categoria_visitas__liquidacion_general__municipalidad_id=municipalidad_id
            )
        if numero_liquidacion is not None:
            qs = qs.filter(
                liquidacion_por_categoria_visitas__liquidacion_general__inspeccion_obra__numero=numero_liquidacion
            )

        total = qs.count()
        if sin_paginacion:
            return list(qs), total
        offset = (page - 1) * page_size
        objects = list(qs[offset : offset + page_size])
        return objects, total
