"""Domain constants — choices and status definitions."""

from django.db import models


class DelegadoStatus(models.TextChoices):
    """Status choices for Delegado."""

    ACTIVO = "ACTIVO", "Activo"
    INACTIVO = "INACTIVO", "Inactivo"
    SUSPENDIDO = "SUSPENDIDO", "Suspendido"


class TipoDelegado(models.TextChoices):
    """Tipo de Delegado."""

    TITULAR = "TITULAR", "Titular"
    ALTERNO = "ALTERNO", "Alterno"


class CategoriaDelegado(models.TextChoices):
    """Categoría del Delegado para filter en endpoint de liquidaciones."""

    EDIFICACIONES = "Edificaciones", "Edificaciones"
    HABILITACIONES_URBANAS = "Habilitaciones Urbanas", "Habilitaciones Urbanas"


class CategoriaIO(models.TextChoices):
    """Categoría del Inspector de Operaciones (1-4)."""

    CAT_1 = "1", "Categoría 1"
    CAT_2 = "2", "Categoría 2"
    CAT_3 = "3", "Categoría 3"
    CAT_4 = "4", "Categoría 4"


class EstadoLiquidacion(models.TextChoices):
    """Estado de LiquidacionGeneral — Fase E solo usa PENDIENTE y PAGADA."""

    PENDIENTE = "PENDIENTE", "Pendiente"
    PAGADA = "PAGADA", "Pagada"

    # Deprecated states (Fase E — kept for historical data migration reference only):
    # APROBADA = "APROBADA", "Aprobada"
    # REINGRESADA = "REINGRESADA", "Reingresada"
    # RECHAZADA = "RECHAZADA", "Rechazada"

class ModoContinuidadVisitas(models.TextChoices):
    """
    Modo de la transición del bloque de CONTINUIDAD de visitas (Inspección de Obra).

    Es el discriminador del PATCH de IO (`liquidacion_tipo.continuidad.modo`).
    Las tres transiciones viajan por la MISMA transacción del PATCH: no existe
    un endpoint dedicado.

    - ACTIVAR    → crea la fila `LiquidacionContinuidadVisitas` de B; la cabecera
                   pasa a cobrar la DIFERENCIA (valor completo − crédito).
    - MANTENER   → actualiza la fila existente (crédito, pendientes, referencia,
                   observación) y reaplica la diferencia.
    - DESACTIVAR → elimina la fila y RESTAURA los montos normales de B
                   (la cabecera vuelve a cobrar el valor completo del trabajo).
    """

    ACTIVAR = "activar", "Activar continuidad"
    MANTENER = "mantener", "Mantener continuidad"
    DESACTIVAR = "desactivar", "Desactivar continuidad"


class ModoCotizacionVisitas(models.TextChoices):
    """
    Modo de COTIZACIÓN del motor IO (Visitas). Discriminador de la API.

    Es el discriminador del payload de cotización (`modo_cotizacion`): el
    preview de IO responde con el MISMO motor que usa el guardado.

    - NORMAL     → la cotización vigente: valor completo de B, sin continuidad.
    - CONTINUAR  → la liquidación continúa un trabajo previo: el valor completo
                   de B menos el crédito derivado del bruto declarado.

    NO confundir con `ModoContinuidadVisitas` (activar/mantener/desactivar):
    aquel es el discriminador de la OPERACIÓN de continuidad del PATCH.
    """

    NORMAL = "NORMAL", "Normal"
    CONTINUAR = "CONTINUAR", "Continuar"


class DictamenRevision(models.TextChoices):
    """Dictamen de revision asociado a un delegado de liquidacion."""

    CONFORME = "CONFORME", "Conforme"
    NO_CONFORME = "NO_CONFORME", "No conforme"
    PENDIENTE = "PENDIENTE", "Pendiente"
    AP_OB = "AP_OB", "AP.OB."


class TipoTramiteEdificaciones(models.TextChoices):
    """Tipo de trámite para liquidaciones de edificaciones."""

    OBRA_NUEVA = "OBRA_NUEVA", "Obra Nueva"
    DEMOLICION = "DEMOLICION", "Demolición"
    AMPLIACION = "AMPLIACION", "Ampliación"
    REMODELACION = "REMODELACION", "Remodelación"
    MODIFICACION_LICENCIA = "MODIFICACION_LICENCIA", "Modificación de Licencia"
    VARIACION_PROYECTO_APROBADO = "VARIACION_PROYECTO_APROBADO", "Variación Proyecto Aprobado"
    REINTEGRO = "REINTEGRO", "Reintegro"
    PROYECTO_CON_PLANTAS_TIPICAS = "PROYECTO_CON_PLANTAS_TIPICAS", "Proyecto con Plantas Típicas"


# Constants for tramite types that allow valor_base_calculo different from valor_proyecto
PROYECTO_CON_PLANTAS_TIPICAS_TIPO = "PROYECTO_CON_PLANTAS_TIPICAS"
MODIFICACION_LICENCIA_TIPO = "MODIFICACION_LICENCIA"
VARIACION_PROYECTO_APROBADO_TIPO = "VARIACION_PROYECTO_APROBADO"
    

class TipoLiquidacion(models.TextChoices):
    """Tipo de liquidación/formulario de obra."""

    EDIFICACION = "EDIFICACION", "Edificación"
    HABILITACION_URBANA = "HABILITACION_URBANA", "Habilitación Urbana"
    MECANICA_SUELOS = "MECANICA_SUELOS", "Mecánica de Suelos"
    IMPACTO_VIAL = "IMPACTO_VIAL", "Impacto Vial"
    TALUDES = "TALUDES", "Taludes"
    INSPECCION_OBRA = "INSPECCION_OBRA", "Inspección de Obra"


# ── PO detail requirement ─────────────────────────────────────────────────────────
# Liquidaciones that use LiquidacionPorcentajeObra (PO calculation) and therefore
# require LiquidacionPorcentajeObraDetalle for candidate filtering.
# M2 types (HABILITACION_URBANA, MECANICA_SUELOS) and INSPECCION_OBRA use
# LiquidacionPorMetroCuadrado and do NOT require PO detail.
PO_TIPOS_CON_DETALLE = {
    TipoLiquidacion.EDIFICACION,
    TipoLiquidacion.IMPACTO_VIAL,
    TipoLiquidacion.TALUDES,
}


class TramiteAccion(models.TextChoices):
    """Acción de trámite asignada según el endpoint usado."""

    A="A"
    B="B"
    C="C"
    D="D"


# ── Slug → TipoLiquidacion mapping ─────────────────────────────────────────────

# Mapas de slug (usado en URLs y payloads frontend) → valor enum TipoLiquidacion.
# Se usan para normalizar tipo_liquidacion en requests de cotizar/crear.
KIND_SLUG_TO_TIPO_LIQUIDACION: dict[str, str] = {
    "edificacion": TipoLiquidacion.EDIFICACION,
    "edificaciones": TipoLiquidacion.EDIFICACION,
    "habilitacion-urbana": TipoLiquidacion.HABILITACION_URBANA,
    "mecanica-suelos": TipoLiquidacion.MECANICA_SUELOS,
    "impacto-vial": TipoLiquidacion.IMPACTO_VIAL,
    "taludes": TipoLiquidacion.TALUDES,
    "inspeccion-obra": TipoLiquidacion.INSPECCION_OBRA,
}

TIPO_LIQUIDACION_TO_KIND_SLUG: dict[str, str] = {v: k for k, v in KIND_SLUG_TO_TIPO_LIQUIDACION.items()}


# Maximum number of revisions allowed for any liquidacion (odd numbers: 1, 3, 5)
MAX_REVISIONES = 5

# Allowed revision numbers — single source of truth for backend validation.
# `numero_revision` is an editable classification chosen by the user, restricted to the
# odd sequence 1 → 3 → 5 (never above MAX_REVISIONES).
NUMERO_REVISION_PERMITIDOS: tuple[int, ...] = (1, 3, 5)

# ── Tipos con revisión editable ─────────────────────────────────────────────────
# Tipos cuyo `numero_revision` es una ETIQUETA EDITABLE elegida por el usuario
# (se puede editar mientras la liquidación esté PENDIENTE).
# Inspección de Obra es revision-less: su `numero_revision` permanece FIJA en 1
# y queda fuera del cambio de revisión editable.
TIPOS_CON_REVISION_EDITABLE: set[str] = {
    TipoLiquidacion.EDIFICACION,
    TipoLiquidacion.HABILITACION_URBANA,
    TipoLiquidacion.MECANICA_SUELOS,
    TipoLiquidacion.IMPACTO_VIAL,
    TipoLiquidacion.TALUDES,
}


def normalizar_tipo_liquidacion(tipo_liquidacion: str) -> str:
    """
    Normaliza un tipo_liquidacion que puede venir como slug (frontend) o como enum (backend).

    - Si ya es un valor enum válido de TipoLiquidacion, lo retorna tal cual.
    - Si es un slug conocido, lo convierte al valor enum correspondiente.
    - Si no es reconocido, retorna el valor original sin modificación.

    Args:
        tipo_liquidacion: Slug (ej. "habilitacion-urbana") o enum (ej. "HABILITACION_URBANA").

    Returns:
        Valor enum normalizado (ej. "HABILITACION_URBANA").
    """
    # Si ya es un valor enum válido, retornarlo
    if tipo_liquidacion in TipoLiquidacion.values:
        return tipo_liquidacion

    # Si es un slug conocido, convertir a enum
    if tipo_liquidacion in KIND_SLUG_TO_TIPO_LIQUIDACION:
        return KIND_SLUG_TO_TIPO_LIQUIDACION[tipo_liquidacion]

    # No reconocido, retornar original (permitirá al caller manejar el error si corresponde)
    return tipo_liquidacion


class ModoCalculoLiquidacion(models.TextChoices):
    """Modo de cálculo de una LiquidacionGeneral."""

    TARIFA = "TARIFA", "Tarifa"
    MANUAL = "MANUAL", "Manual"


class EstrategiaCotizacionPO(models.TextChoices):
    """Estrategia de cotización del motor PO (PorcentajeObra) de Edificaciones.

    Son exactamente cuatro estrategias:

    - ``NORMAL_SELECCIONADAS``: cada especialidad seleccionada suma la tarifa
      fija y genera su propio detalle. Nunca acumula.
    - ``TARIFA_HABILITADAS_PARTICIPANTES``: el padre se calcula sobre todas las
      habilitadas (H) y sólo los participantes generan detalle; la diferencia
      queda registrada como acumulación.
    - ``TOTAL_EXPLICITO``: el usuario ingresa el total final con IGV y el
      backend extrae el subtotal; los porcentajes se persisten como NULL.
      El importe se reparte entre H habilitadas (universo de cobro), NO entre
      las seleccionadas.
    - ``TOTAL_EXPLICITO_SELECCIONADAS``: el total (y opcionalmente el subtotal)
      es explícito y autoritativo, y se reparte EXCLUSIVAMENTE entre las
      especialidades SELECCIONADAS. Nunca exige, resuelve ni persiste H
      (habilitadas): ``cantidad_especialidades_habilitadas`` queda NULL. Los
      porcentajes de detalle y el porcentaje de tarifa se guardan como
      REFERENCIA (no son fórmula). Es el modo de regularización del histórico
      en el que el importe correspondía a una sola especialidad pero se
      repartió por el universo de habilitadas.

    No confundir con ``ModoCalculoLiquidacion``: aquel indica el ORIGEN del
    monto (tarifa vs manual) y es transversal a todos los motores.
    """

    NORMAL_SELECCIONADAS = "NORMAL_SELECCIONADAS", "Normal - seleccionadas"
    TARIFA_HABILITADAS_PARTICIPANTES = (
        "TARIFA_HABILITADAS_PARTICIPANTES",
        "Tarifa habilitadas participantes",
    )
    TOTAL_EXPLICITO = "TOTAL_EXPLICITO", "Total explícito"
    TOTAL_EXPLICITO_SELECCIONADAS = (
        "TOTAL_EXPLICITO_SELECCIONADAS",
        "Total explícito seleccionadas",
    )


class EstadoCalculoCandidata(models.TextChoices):
    """Estado de la verificación del cálculo de una candidata del RH Delegado.

    Es un valor ADVISORY: el frontend lo muestra como icono y nunca bloquea
    la selección de la candidata ni la creación del RH.

    - ``NORMAL``: los snapshots persistidos son coherentes entre sí.
    - ``NO_VERIFICABLE``: no hay datos suficientes (o el motor no es
      determinista) para replayar la fórmula; NO es un error.
    - ``INCONSISTENTE``: los snapshots persistidos se contradicen.
    """

    NORMAL = "NORMAL", "Normal"
    NO_VERIFICABLE = "NO_VERIFICABLE", "No verificable"
    INCONSISTENTE = "INCONSISTENTE", "Inconsistente"


class MotivoCalculoCandidata(models.TextChoices):
    """    Códigos de MÁQUINA del motivo del estado de cálculo.

    El backend NUNCA emite prosa: sólo el código. La etiqueta humana vive en
    el frontend (`rh-delegado-mensual.schema.ts`).
    """

    # ── NORMAL ──────────────────────────────────────────────────────────────
    OK = "OK", "Correcto"

    # ── NO_VERIFICABLE ──────────────────────────────────────────────────────
    MODO_MANUAL = "MODO_MANUAL", "Modo manual"
    TOTAL_EXPLICITO = "TOTAL_EXPLICITO", "Total explícito"
    TOTAL_EXPLICITO_SELECCIONADAS = (
        "TOTAL_EXPLICITO_SELECCIONADAS",
        "Total explícito seleccionadas",
    )
    MOTOR_NO_SOPORTADO = "MOTOR_NO_SOPORTADO", "Motor no soportado"
    SIN_DATOS = "SIN_DATOS", "Sin datos"
    SIN_TARIFA = "SIN_TARIFA", "Sin tarifa"
    SIN_DETALLE_ESPECIALIDAD = (
        "SIN_DETALLE_ESPECIALIDAD",
        "Sin detalle de especialidad",
    )

    # ── INCONSISTENTE ───────────────────────────────────────────────────────
    DIFERENCIA_SUBTOTAL_PADRE = "DIFERENCIA_SUBTOTAL_PADRE", "Diferencia en subtotal padre"
    DIFERENCIA_ACUMULACION = "DIFERENCIA_ACUMULACION", "Diferencia en acumulación"
    DIFERENCIA_DETALLE = "DIFERENCIA_DETALLE", "Diferencia en detalle"
    DIFERENCIA_ATRIBUCION_ESPECIALIDAD = (
        "DIFERENCIA_ATRIBUCION_ESPECIALIDAD",
        "Diferencia en la atribución del importe a la especialidad",
    )
    DIFERENCIA_SUBTOTAL = "DIFERENCIA_SUBTOTAL", "Diferencia en subtotal"
    DIFERENCIA_TOTAL = "DIFERENCIA_TOTAL", "Diferencia en total"


# ── Bulk operation admin entry (alta masiva) ─────────────────────────────────────
# Logical columns of the Excel/import contract for the delegated and inspector
# operations. They are the single source of truth shared by the admin bulk
# grid, the XLSX template and the import Resources, so the three consumers
# can never drift apart.

DELEGADO_OPERACION_IMPORT_COLUMNS: tuple[str, ...] = (
    "cip",
    "municipalidad_codigo",
    "tipo",
    "tipo_liquidacion_codigo",
    "especialidad_nombre",
    "vigencia_inicio",
    "vigencia_fin",
)

INSPECTOR_OPERACION_IMPORT_COLUMNS: tuple[str, ...] = (
    "cip",
    "categoria",
    "tipo_liquidacion_codigo",
    "especialidad_nombre",
    "vigencia_inicio",
    "vigencia_fin",
)

# Guidance about the usual validity period. Purely informational: no date range
# is validated anywhere — the period rules live in the model constraints and are
# inherited from the importer.
VIGENCIA_DELEGADOS_GUIDANCE = (
    "Período habitual de vigencia: 1 de septiembre a 31 de agosto del año "
    "siguiente (referencia orientativa, no bloquea el registro)."
)

VIGENCIA_INSPECTORES_GUIDANCE = (
    "Período habitual de vigencia: 1 de agosto a 31 de julio del año "
    "siguiente (referencia orientativa, no bloquea el registro)."
)
