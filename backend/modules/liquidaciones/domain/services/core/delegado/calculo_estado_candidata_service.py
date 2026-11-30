"""
CalculoEstadoCandidataService — clasificación ADVISORY del cálculo de una
candidata del RH Mensual Delegado.

REGLA DE ORO
------------
La clasificación se deriva EXCLUSIVAMENTE de los SNAPSHOTS PERSISTIDOS en la
liquidación (valor declarado, porcentajes, H, derechos, área, costo por m²,
IGV/UIT referenciados). NUNCA:

- resuelve la TARIFA VIGENTE (el motor PO/M2 no debe volver a correr);
- usa la `TasaDelegado` vigente (es volátil y no pertenece a la liquidación);
- escribe en la base de datos (es estrictamente read-only).

Es la misma línea que sigue `liquidacion_patch_porcentaje_obra_service`: para
reconciliar hay que usar las tarifas HISTÓRICAS de la liquidación, no las de
hoy.

PRECEDENCIA
-----------
    NO_VERIFICABLE  >  INCONSISTENTE  >  NORMAL

`NO_VERIFICABLE` no es un error: significa que NO hay datos suficientes (o el
motor no es determinista) para replayar la fórmula. `INCONSISTENTE` sí lo es:
los snapshots persistidos se contradicen entre sí.

TOLERANCIA
----------
S/ 0.02 (INCLUSIVA). Sólo una diferencia MAYOR a dos céntimos marca
INCONSISTENTE. El redondeo del reparto de detalles (el último detalle absorbe
el resto) puede mover el importe de una especialidad hasta 0.02: con 0.01
esos casos legítimos se reportaban como inconsistentes.

LEGACY
------
El flag `LiquidacionGeneral.legacy` NO es un atajo: una liquidación importada
del legacy se clasifica con el MISMO clasificador que cualquier otra. Sólo es
`NO_VERIFICABLE` cuando falta (o no es soportable) algún dato persistido
necesario para replayar la fórmula — y el motivo dice cuál falta.

REQUISITOS DEL LLAMADOR
-----------------------
La liquidación debe llegar con las relaciones precargadas (prefetch), o el
servicio hará N+1 queries:

    select_related("liquidacion_porcentaje_obra", "igv_id", "uit_id")
    prefetch_related(
        "liquidacion_porcentaje_obra__detalles",
        "liquidacion_porcentaje_obra__acumulacion",
        "liquidacion_m2",
    )
"""
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from django.core.exceptions import ObjectDoesNotExist

from modules.liquidaciones.domain.constants import (
    EstadoCalculoCandidata,
    EstrategiaCotizacionPO,
    ModoCalculoLiquidacion,
    MotivoCalculoCandidata,
)
from modules.liquidaciones.domain.results.delegado.delegado_result import (
    CalculoCandidataResult,
    CalculoDiferenciaResult,
)


# ── Constantes aritméticas ────────────────────────────────────────────────────

DOS_DECIMALES = Decimal("0.01")
TOLERANCIA = Decimal("0.02")

# Motivo INCONSISTENTE por comparación fallida.
_MOTIVO_POR_CAMPO = {
    "subtotal_padre": MotivoCalculoCandidata.DIFERENCIA_SUBTOTAL_PADRE,
    "acumulacion": MotivoCalculoCandidata.DIFERENCIA_ACUMULACION,
    "detalle_especialidad": MotivoCalculoCandidata.DIFERENCIA_DETALLE,
    "atribucion_especialidad": (
        MotivoCalculoCandidata.DIFERENCIA_ATRIBUCION_ESPECIALIDAD
    ),
    "subtotal_liquidacion": MotivoCalculoCandidata.DIFERENCIA_SUBTOTAL,
    "total_liquidacion": MotivoCalculoCandidata.DIFERENCIA_TOTAL,
}


def _dec(value) -> Optional[Decimal]:
    """Convierte a Decimal sin arrastrar error de coma flotante."""
    if value is None:
        return None
    return Decimal(str(value))


def _cuantizar(valor: Decimal) -> Decimal:
    return valor.quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)


def _dentro_de_tolerancia(esperado: Decimal, registrado: Decimal) -> bool:
    return abs(esperado - registrado) <= TOLERANCIA


def _reverse_one_to_one(instance, nombre: str):
    """Devuelve la relación inversa OneToOne o None si no existe.

    Django lanza `RelatedObjectDoesNotExist` cuando la fila no existe; con
    `select_related` devuelve None. Se normalizan ambos casos.
    """
    try:
        return getattr(instance, nombre)
    except ObjectDoesNotExist:
        return None


class CalculoEstadoCandidataService:
    """
    Clasificador read-only del cálculo de una candidata del RH Delegado.

    Recibe la `LiquidacionGeneral` YA precargada y la especialidad por la que
    se postula. Devuelve el bloque `calculo` del contrato anidado.
    """

    # ── API pública ─────────────────────────────────────────────────────────

    def clasificar(
        self,
        liquidacion_general,
        especialidad_revision_id,
    ) -> CalculoCandidataResult:
        """
        Clasifica la candidata. `especialidad_revision_id` es el id de la
        `EspecialidadRevision` por la que la candidata se ofrece (la que el
        RHDelegadoMensualCotizarFlujo usará para extraer el importe).
        """
        if liquidacion_general.modo_calculo == ModoCalculoLiquidacion.MANUAL:
            return self._no_verifiable(
                MotivoCalculoCandidata.MODO_MANUAL,
                self._estrategia(liquidacion_general),
            )

        # NOTA: `liquidacion_general.legacy` NO corta el camino. Una
        # liquidación importada del legacy se clasifica con el MISMO
        # clasificador: si sus snapshots persistidos permiten replayar la
        # fórmula, el veredicto es NORMAL o INCONSISTENTE. Sólo es
        # NO_VERIFICABLE cuando falta el dato persistido necesario (y el
        # motivo dice cuál).

        po = _reverse_one_to_one(liquidacion_general, "liquidacion_porcentaje_obra")
        if po is not None:
            return self._clasificar_po(liquidacion_general, po, especialidad_revision_id)

        m2_rows = list(liquidacion_general.liquidacion_m2.all())
        if len(m2_rows) == 1:
            return self._clasificar_m2(liquidacion_general, m2_rows[0])
        if not m2_rows:
            # IO (Inspección de Obra) u otro motor sin wrapper PO/M2.
            return self._no_verifiable(
                MotivoCalculoCandidata.MOTOR_NO_SOPORTADO,
                None,
            )
        # La relación inversa de M2 es un FK manager: puede haber varias filas.
        return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, None)

    # ── Rama PO (Porcentaje de Obra) ────────────────────────────────────────

    def _clasificar_po(
        self,
        lg,
        po,
        especialidad_revision_id,
    ) -> CalculoCandidataResult:
        estrategia = po.estrategia_cotizacion

        # El total explícito es AUTORITATIVO: la fórmula de tarifa no aplica.
        if estrategia in (
            EstrategiaCotizacionPO.TOTAL_EXPLICITO,
            EstrategiaCotizacionPO.TOTAL_EXPLICITO_SELECCIONADAS,
        ):
            return self._no_verifiable(
                MotivoCalculoCandidata.TOTAL_EXPLICITO
                if estrategia == EstrategiaCotizacionPO.TOTAL_EXPLICITO
                else MotivoCalculoCandidata.TOTAL_EXPLICITO_SELECCIONADAS,
                estrategia,
            )

        if po.valor_declarado is None or po.porcentaje_liquidacion is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, estrategia)

        # El porcentaje del padre es la BASE de la atribución por
        # especialidad: sin él (o en cero) no hay reparto que verificar.
        if _dec(po.porcentaje_liquidacion) <= 0:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, estrategia)

        if lg.sub_total is None or lg.total is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, estrategia)

        detalles = list(po.detalles.all())
        detalle = self._detalle_de_especialidad(detalles, especialidad_revision_id)
        if detalle is None:
            return self._no_verifiable(
                MotivoCalculoCandidata.SIN_DETALLE_ESPECIALIDAD,
                estrategia,
            )

        # El PORCENTAJE APLICADO es el snapshot de la tarifa de la
        # especialidad: sin él no se puede atribuir importe. (La FK
        # `tarifa_aplicada` es procedencia, no insumo de cálculo: las
        # liquidaciones importadas del legacy no la enlazan y aun así
        # conservan el porcentaje persistido.)
        if detalle.porcentaje_aplicado is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_TARIFA, estrategia)

        igv = self._resolver_igv(lg)
        uit = self._resolver_uit(lg)

        diferencias: list[CalculoDiferenciaResult] = []
        faltantes: list[str] = []

        # (A) Subtotal del padre: valor declarado × porcentaje, con piso UIT y
        #     tope de derecho — la misma aritmética del motor PO.
        esperado_padre, falta_uit = self._esperar_subtotal_padre(po, lg, uit)
        if falta_uit:
            faltantes.append(MotivoCalculoCandidata.SIN_DATOS)
        elif not _dentro_de_tolerancia(esperado_padre, lg.sub_total):
            diferencias.append(
                CalculoDiferenciaResult(
                    campo="subtotal_padre",
                    esperado=esperado_padre,
                    registrado=lg.sub_total,
                    diferencia=esperado_padre - lg.sub_total,
                )
            )

        # (B) Atribución del importe a la especialidad seleccionada.
        #     El importe esperado se deriva del PORCENTAJE atribuible a la
        #     especialidad (snapshot persistido) sobre el porcentaje del
        #     padre. NUNCA de un divisor constante (tipo H = 3) ni del número
        #     de candidatas: una tarifa de UNA sola especialidad al 0.05 %
        #     sigue siendo 0.05 %, y un total de 0.15 % repartido entre
        #     H = 3 especialidades da 0.05 % a la seleccionada.
        pct_padre = _dec(po.porcentaje_liquidacion)
        pct_atribuible = self._atribucion_especialidad(po, detalle)
        if pct_atribuible is None:
            faltantes.append(MotivoCalculoCandidata.SIN_DATOS)
        else:
            esperado_atribucion = _cuantizar(
                lg.sub_total * pct_atribuible / pct_padre
            )
            registrado_atribucion = _dec(detalle.subtotal)
            if not _dentro_de_tolerancia(
                esperado_atribucion, registrado_atribucion
            ):
                diferencias.append(
                    CalculoDiferenciaResult(
                        campo="atribucion_especialidad",
                        esperado=esperado_atribucion,
                        registrado=registrado_atribucion,
                        diferencia=esperado_atribucion - registrado_atribucion,
                    )
                )

        # (C) Padre vs Σ detalles vs acumulación — la regla de H habilitadas.
        #     Con H = 3 y menos participantes, Σ detalles < padre POR DISEÑO:
        #     la diferencia se mide contra la acumulación persistida.
        suma_detalles = sum((_dec(d.subtotal) for d in detalles), Decimal("0"))
        acumulacion = _reverse_one_to_one(po, "acumulacion")
        acumulado_esperado = (
            _dec(acumulacion.subtotal_acumulado)
            if acumulacion is not None
            else Decimal("0")
        )
        diferencia_no_distribuida = lg.sub_total - suma_detalles
        if not _dentro_de_tolerancia(diferencia_no_distribuida, acumulado_esperado):
            diferencias.append(
                CalculoDiferenciaResult(
                    campo="acumulacion",
                    esperado=acumulado_esperado,
                    registrado=diferencia_no_distribuida,
                    diferencia=acumulado_esperado - diferencia_no_distribuida,
                )
            )

        # (D) Coherencia interna del detalle de la especialidad.
        #     Se replayan los fallbacks NULL de `get_importes_po_detalle`:
        #     importe_parcial NULL → subtotal; ajuste_redondeo NULL → 0.00.
        importe_parcial = (
            _dec(detalle.importe_parcial)
            if detalle.importe_parcial is not None
            else _dec(detalle.subtotal)
        )
        ajuste_redondeo = (
            _dec(detalle.ajuste_redondeo)
            if detalle.ajuste_redondeo is not None
            else Decimal("0.00")
        )
        esperado_detalle = importe_parcial + ajuste_redondeo
        registrado_detalle = _dec(detalle.subtotal)
        if not _dentro_de_tolerancia(esperado_detalle, registrado_detalle):
            diferencias.append(
                CalculoDiferenciaResult(
                    campo="detalle_especialidad",
                    esperado=esperado_detalle,
                    registrado=registrado_detalle,
                    diferencia=esperado_detalle - registrado_detalle,
                )
            )

        # (E) Total global: subtotal + IGV sobre el subtotal.
        if igv is None:
            faltantes.append(MotivoCalculoCandidata.SIN_DATOS)
        else:
            igv_monto = _cuantizar(lg.sub_total * igv)
            esperado_total = _cuantizar(lg.sub_total + igv_monto)
            if not _dentro_de_tolerancia(esperado_total, lg.total):
                diferencias.append(
                    CalculoDiferenciaResult(
                        campo="total_liquidacion",
                        esperado=esperado_total,
                        registrado=lg.total,
                        diferencia=esperado_total - lg.total,
                    )
                )

        return self._resolver_estado(estrategia, diferencias, faltantes)

    @staticmethod
    def _atribucion_especialidad(po, detalle) -> Optional[Decimal]:
        """
        Porcentaje ATRIBUIBLE a la especialidad seleccionada.

        Se deriva de la ESTRATEGIA persistida y de los snapshots del padre —
        nunca de un divisor constante (tipo ``H = 3``) ni del número de
        candidatas de la lista:

        - ``TARIFA_HABILITADAS_PARTICIPANTES``: el padre cobra ``H × f``, así
          que cada participante se lleva la cuota unitaria ``f``
          (``porcentaje_tarifa`` persistido). Si ``f`` no está persistido se
          deriva de ``porcentaje_liquidacion / H``.
        - ``NORMAL_SELECCIONADAS``: el porcentaje del propio detalle (el de su
          tarifa seleccionada). Una tarifa de UNA sola especialidad al 0.05 %
          sigue siendo 0.05 %: NO se divide por H aunque existieran 3
          especialidades habilitadas.

        En ambos casos el resultado es un PORCENTAJE: el reparto se calcula
        como ``subtotal_padre × pct_atribuible / pct_padre``.
        """
        pct_detalle = _dec(detalle.porcentaje_aplicado)
        if pct_detalle is None:
            return None

        if (
            po.estrategia_cotizacion
            == EstrategiaCotizacionPO.TARIFA_HABILITADAS_PARTICIPANTES
        ):
            pct_tarifa = _dec(po.porcentaje_tarifa)
            if pct_tarifa is not None:
                return pct_tarifa
            habilitadas = po.cantidad_especialidades_habilitadas
            pct_padre = _dec(po.porcentaje_liquidacion)
            if habilitadas and pct_padre is not None:
                return pct_padre / Decimal(habilitadas)

        return pct_detalle

    def _esperar_subtotal_padre(
        self,
        po,
        lg,
        uit: Optional[Decimal],
    ) -> tuple[Optional[Decimal], bool]:
        """
        Replay del subtotal del padre PO.

        Devuelve ``(esperado, falta_uit)``:
        - ``falta_uit`` True → no se puede determinar el esperado porque el
          piso UIT no es resoluble y el tope no explica la diferencia.
        """
        bruto = _dec(po.valor_declarado) * _dec(po.porcentaje_liquidacion)
        tope = _dec(po.derecho_maximo)

        # Si el bruto ya alcanza el tope, el piso no puede cambiar el resultado:
        # el motor aplica el tope DESPUÉS del piso.
        if tope is not None and bruto >= tope:
            return _cuantizar(tope), False

        if po.porcentaje_minimo_uit is not None:
            if uit is None:
                return None, True
            bruto = max(bruto, uit * _dec(po.porcentaje_minimo_uit))

        if tope is not None and bruto > tope:
            bruto = tope

        return _cuantizar(bruto), False

    @staticmethod
    def _detalle_de_especialidad(detalles, especialidad_revision_id):
        for detalle in detalles:
            if str(detalle.especialidad_id) == str(especialidad_revision_id):
                return detalle
        return None

    # ── Rama M2 (Por Metro Cuadrado) ─────────────────────────────────────────

    def _clasificar_m2(self, lg, m2) -> CalculoCandidataResult:
        # `costo_por_m2` es el snapshot de la tarifa (bruto, ya con IGV):
        # sin él no hay fórmula que replayar. La FK `tarifa_aplicada` es
        # procedencia, no insumo de cálculo.
        if m2.costo_por_m2 is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_TARIFA, None)

        if m2.area_m2 is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, None)

        if lg.sub_total is None or lg.total is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, None)

        igv = self._resolver_igv(lg)
        if igv is None:
            return self._no_verifiable(MotivoCalculoCandidata.SIN_DATOS, None)

        diferencias: list[CalculoDiferenciaResult] = []

        # total = clamp(área × costo_por_m2, piso, tope) — el motor M2
        # (legacy y no legacy) recorta el BRUTO con el derecho aplicado y
        # recién después deriva el subtotal del total recortado.
        total_calculado = self._recortar_total_m2(
            _dec(m2.area_m2) * _dec(m2.costo_por_m2), m2
        )
        esperado_total = _cuantizar(total_calculado)
        if not _dentro_de_tolerancia(esperado_total, lg.total):
            diferencias.append(
                CalculoDiferenciaResult(
                    campo="total_liquidacion",
                    esperado=esperado_total,
                    registrado=lg.total,
                    diferencia=esperado_total - lg.total,
                )
            )

        # subtotal = total / (1 + IGV)
        esperado_subtotal = _cuantizar(total_calculado / (Decimal("1") + igv))
        if not _dentro_de_tolerancia(esperado_subtotal, lg.sub_total):
            diferencias.append(
                CalculoDiferenciaResult(
                    campo="subtotal_liquidacion",
                    esperado=esperado_subtotal,
                    registrado=lg.sub_total,
                    diferencia=esperado_subtotal - lg.sub_total,
                )
            )

        return self._resolver_estado(None, diferencias, [])

    @staticmethod
    def _recortar_total_m2(total: Decimal, m2) -> Decimal:
        """
        Aplica el recorte (piso/tope) del motor M2 sobre el total bruto.

        El `derecho_minimo`/`derecho_maximo` persistidos en la liquidación M2
        son el snapshot del derecho aplicado: el motor recorta el bruto y
        deriva el subtotal del total YA recortado.
        """
        minimo = _dec(m2.derecho_minimo)
        maximo = _dec(m2.derecho_maximo)

        if minimo is not None and total < minimo:
            return minimo
        if maximo is not None and total > maximo:
            return maximo
        return total

    # ── Resolución de tasas desde referencias persistidas ───────────────────

    @staticmethod
    def _resolver_igv(lg) -> Optional[Decimal]:
        """
        IGV histórico de la liquidación.

        Prioriza el snapshot (`igv_snapshot`); si no existe, usa el valor de la
        REFERENCIA persistida (`igv_id`), que apunta al registro de IGV vigente
        en la fecha de la liquidación — nunca al IGV vigente de hoy.
        """
        if lg.igv_snapshot is not None:
            return _dec(lg.igv_snapshot)
        if lg.igv_id_id is not None:
            igv = lg.igv_id
            if igv is not None:
                return _dec(igv.valor)
        return None

    @staticmethod
    def _resolver_uit(lg) -> Optional[Decimal]:
        """
        UIT histórica de la liquidación (misma política que el IGV).
        """
        if lg.uit_snapshot is not None:
            return _dec(lg.uit_snapshot)
        if lg.uit_id_id is not None:
            uit = lg.uit_id
            if uit is not None:
                return _dec(uit.valor)
        return None

    @staticmethod
    def _estrategia(lg) -> Optional[str]:
        po = _reverse_one_to_one(lg, "liquidacion_porcentaje_obra")
        return po.estrategia_cotizacion if po is not None else None

    # ── Construcción del resultado ───────────────────────────────────────────

    @staticmethod
    def _resolver_estado(
        estrategia: Optional[str],
        diferencias: list[CalculoDiferenciaResult],
        faltantes: list[str],
    ) -> CalculoCandidataResult:
        """
        Precedencia NO_VERIFICABLE > INCONSISTENTE > NORMAL.
        """
        if faltantes:
            return CalculoCandidataResult(
                estado=EstadoCalculoCandidata.NO_VERIFICABLE,
                motivo=faltantes[0],
                estrategia_cotizacion=estrategia,
                diferencias=[],
            )

        if diferencias:
            motivo = _MOTIVO_POR_CAMPO.get(diferencias[0].campo, "DIFERENCIA_DETALLE")
            return CalculoCandidataResult(
                estado=EstadoCalculoCandidata.INCONSISTENTE,
                motivo=motivo,
                estrategia_cotizacion=estrategia,
                diferencias=diferencias,
            )

        return CalculoCandidataResult(
            estado=EstadoCalculoCandidata.NORMAL,
            motivo=MotivoCalculoCandidata.OK,
            estrategia_cotizacion=estrategia,
            diferencias=[],
        )

    @staticmethod
    def _no_verifiable(
        motivo: str,
        estrategia: Optional[str],
    ) -> CalculoCandidataResult:
        return CalculoCandidataResult(
            estado=EstadoCalculoCandidata.NO_VERIFICABLE,
            motivo=motivo,
            estrategia_cotizacion=estrategia,
            diferencias=[],
        )
