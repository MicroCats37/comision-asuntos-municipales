/**
 * Zod schemas for RH Delegado Mensual — cotizar/crear endpoints.
 * Endpoint: POST /finanzas/recibos-delegados/cotizar, POST /finanzas/recibos-delegados/crear
 * Body In: { cip, periodo, items: [{liquidacion_general_id, especialidad_revision_id}] }
 * Body Out: { delegado: {id, nombre_completo, cip}, periodo, items: [{exp_liqui, liquidacion_delegado_id, imp_bruto}], totales }
 *
 * Candidatas: GET /delegados/candidatas?cip={cip}
 *   → DelegadoCandidatasOut: { delegado, candidatas: CandidataOut[], total }
 *   → CandidataOut: { id, expediente, numero_revision, sub_total, total,
 *                     municipalidad_nombre, proyecto_denominacion, tipo_liquidacion,
 *                     especialidad_candidata: { id, nombre },
 *                     calculo: { estado, motivo, estrategia_cotizacion, diferencias[] } }
 */
import { z } from "zod";
import { apiResponseSchema } from "@/types/api.types";

// ── Nested types (mirror backend CandidataOut) ──────────────────────────────────

export const EspecialidadRevisionMinimalSchema = z.object({
  id: z.string(),
  nombre: z.string(),
});

export const TipoLiquidacionMinimalSchema = z.object({
  codigo: z.string(),
  nombre: z.string(),
});

export const DelegadoMinimalSchema = z.object({
  id: z.string(),
  cip: z.string(),
  dni: z.string().nullable(),
  nombre_completo: z.string(),
});

// ── Shared schemas ──────────────────────────────────────────────────────────────

/** Minimal active comprobante data for RH Delegado item rows */
export const LiquidacionComprobanteMinimalSchema = z.object({
  tipo_comprobante: z.string().nullish(),
  serie: z.string().nullish(),
  numero: z.string().nullish(),
  fecha_emision: z.string().nullish(),
});

// ── Cálculo de la candidata (bloque anidado `calculo`) ─────────────────────────
//
// Espejo del contrato `CalculoCandidataOut` del backend
// (`presentation/schemas/delegado/delegado_batch_schemas.py`).
//
// El backend emite CÓDIGOS de máquina; las etiquetas humanas viven en el
// frontend (`components/CalculoEstadoCandidataIcon.tsx`).

/** Estados posibles del cálculo advisory de una candidata. */
export const CALCULO_ESTADO_VALUES = [
  "NORMAL",
  "NO_VERIFICABLE",
  "INCONSISTENTE",
] as const;
export type CalculoEstado = (typeof CALCULO_ESTADO_VALUES)[number];

/**
 * Vocabulario conocido de motivos. El esquema acepta cualquier string para
 * que un motivo nuevo del backend no rompa la lista de candidatas; el
 * frontend cae a un texto genérico cuando el código no está en el mapa.
 */
export const CALCULO_MOTIVO_VALUES = [
  "OK",
  "MODO_MANUAL",
  "TOTAL_EXPLICITO",
  "TOTAL_EXPLICITO_SELECCIONADAS",
  "MOTOR_NO_SOPORTADO",
  "SIN_DATOS",
  "SIN_TARIFA",
  "SIN_DETALLE_ESPECIALIDAD",
  "DIFERENCIA_SUBTOTAL_PADRE",
  "DIFERENCIA_ACUMULACION",
  "DIFERENCIA_DETALLE",
  "DIFERENCIA_ATRIBUCION_ESPECIALIDAD",
  "DIFERENCIA_SUBTOTAL",
  "DIFERENCIA_TOTAL",
] as const;
export type CalculoMotivo = (typeof CALCULO_MOTIVO_VALUES)[number];

/** Una comparación fallida entre el valor recomputado y el persistido. */
export const CalculoDiferenciaSchema = z.object({
  campo: z.string(),
  esperado: z.coerce.number().nullish(),
  registrado: z.coerce.number().nullish(),
  diferencia: z.coerce.number().nullish(),
});
export type CalculoDiferencia = z.infer<typeof CalculoDiferenciaSchema>;

/** Bloque `calculo` de una candidata (anidado, read-only, advisory). */
export const CalculoCandidataSchema = z.object({
  estado: z.enum(CALCULO_ESTADO_VALUES),
  motivo: z.string(),
  estrategia_cotizacion: z.string().nullish(),
  diferencias: z.array(CalculoDiferenciaSchema).default([]),
});
export type CalculoCandidata = z.infer<typeof CalculoCandidataSchema>;

// ── Candidata item (from GET /delegados/candidatas) ────────────────────────────
export const CandidataDelegadoSchema = z.object({
  id: z.string(), // = liquidacion_general_id (UUID string)
  expediente: z.string().nullish(),
  numero_revision: z.coerce.number().int(),
  sub_total: z.number().nullish(),
  total: z.number().nullish(),
  municipalidad_nombre: z.string().nullish(),
  proyecto_denominacion: z.string().nullish(),
  tipo_liquidacion: TipoLiquidacionMinimalSchema.nullish(),
  especialidad_candidata: EspecialidadRevisionMinimalSchema,
  tipo_delegado: z.string(), // TITULAR or ALTERNO
  delegado_operacion_id: z.string(), // UUID string of DelegadoOperacion
  liquidacion_especifica_numero: z.coerce.number().int().nullish(), // numero from specific model
  comprobante_activo: LiquidacionComprobanteMinimalSchema.nullish(), // activo=True comprobante
  /**
   * Estado advisory del cálculo (read-only).
   *
   * El endpoint de candidatas SIEMPRE lo envía. Es `nullish` porque las
   * candidatas que el frontend SINTETIZA en modo edición (a partir de un RH
   * ya persistido) no lo traen: en ese caso no se muestra ningún icono en
   * lugar de fingir un veredicto.
   */
  calculo: CalculoCandidataSchema.nullish(),
});

export type CandidataDelegado = z.infer<typeof CandidataDelegadoSchema>;
export type DelegadoMinimal = z.infer<typeof DelegadoMinimalSchema>;

// ── DelegadoCandidatasOut (GET /delegados/candidatas response) ─────────────────
/** Legacy non-paginated shape — used by existing modals during transition */
export const DelegadoCandidatasSchema = z.object({
  delegado: DelegadoMinimalSchema,
  candidatas: z.array(CandidataDelegadoSchema),
  total: z.number(),
});

/**
 * Paginated candidatas response from Module 1 backend.
 * Uses `items` (not `candidatas`) + pagination metadata.
 */
export const DelegadoCandidatasPaginatedSchema = z.object({
  delegado: DelegadoMinimalSchema,
  items: z.array(CandidataDelegadoSchema),
  total: z.number(),
  page: z.number(),
  page_size: z.number(),
  total_pages: z.number(),
});

export const DelegadoCandidatasResponseSchema = apiResponseSchema(
  DelegadoCandidatasSchema,
);

export const DelegadoCandidatasPaginatedResponseSchema = apiResponseSchema(
  DelegadoCandidatasPaginatedSchema,
);

// ── Input to cotizar + crear ──────────────────────────────────────────────────
// Periodo, dictamen_revision, fecha_presentacion y fecha_revision son por-item:
// se envían en cotizar y se persisten en LiquidacionDelegado durante crear.
export const RHDelegadoCotizarItemInSchema = z.object({
  liquidacion_general_id: z.string(), // UUID string — CandidataDelegado.id
  especialidad_revision_id: z.string(), // UUID string — CandidataDelegado.especialidad_candidata.id
  numero_rh: z.string().optional(), // Número de Orden/RH — se almacena en LiquidacionDelegado.numero_rh
  periodo: z.number().int().optional(), // Año — se almacena en LiquidacionDelegado.periodo
  mes: z.number().int().optional(), // Mes (1-12) — se almacena en LiquidacionDelegado.mes
  dictamen_revision: z.string().optional(), // se almacena en LiquidacionDelegado.dictamen_revision
  fecha_presentacion: z.string().optional(), // ISO date string — se almacena en LiquidacionDelegado.fecha_presentacion
  fecha_revision: z.string().optional(), // ISO date string — se almacena en LiquidacionDelegado.fecha_revision
  delegado_operacion_id: z.string().optional(), // UUID of DelegadoOperacion — falls back to top-level
  /**
   * Expediente deseado de la LiquidacionGeneral de este item.
   *
   * Viaja DENTRO del payload del RH: el backend lo persiste en la MISMA
   * transacción que la mutación del RH (todo o nada). "" = limpiar; ausente =
   * sin cambio.
   */
  expediente: z.string().optional(),
});

export const RHDelegadoCotizarInSchema = z.object({
  cip: z.string(),
  periodo: z.number().int().min(2000).max(2100),
  mes: z.number().int().min(1).max(12),
  delegado_operacion_id: z.string(), // UUID string of DelegadoOperacion — required for new RH flows
  items: z.array(RHDelegadoCotizarItemInSchema),
});

// ── Totales (from cotizar response) ──────────────────────────────────────────
// Note: Backend Decimal fields serialize as JSON strings. Use z.coerce.number()
// so string values like "123.45" parse to numbers while actual numbers are
// passed through unchanged. Invalid non-numeric strings still fail validation.
export const RHDelegadoTotalesSchema = z.object({
  sub_total: z.coerce.number(),
  renta_cip: z.coerce.number(), // 25% CIP
  aporte_codemu: z.coerce.number(), // 5%
  fondo_comun: z.coerce.number(), // 10%
  neto_honorario: z.coerce.number(),
});

// ── Cotizar output (mirrors RHDelegadoCotizarOut) ───────────────────────────────
// Note: Backend Decimal fields serialize as JSON strings. Use z.coerce.number()
// so string values like "123.45" parse to numbers while actual numbers are
// passed through unchanged. Invalid non-numeric strings still fail validation.

/** Variables de cálculo usadas en la cotización del RH Delegado */
export const RHDelegadoVariablesCalculoSchema = z.object({
  tasa_renta_cip: z.coerce.number(), // e.g. 0.25
  tasa_aporte_codemu: z.coerce.number(), // e.g. 0.05
  tasa_fondo_comun: z.coerce.number(), // e.g. 0.10
});

export const RHDelegadoCotizarItemSchema = z.object({
  exp_liqui: z.string(),
  // Draft expediente returned by quotation; exp_liqui remains the persisted identifier.
  expediente: z.string().optional(),
  // liquidacion_general_id and especialidad_revision_id are NOT returned by the backend
  // in the cotizar response — they are input-only fields.
  liquidacion_delegado_id: z.string().nullable().optional(), // backend may send null or omit
  /**
   * Identificador estable de la fila persistida del RH (DetalleHonorarioDelegado).
   * Es el token que el PATCH usa para CONSERVAR la fila en vez de re-agregarla.
   */
  detalle_id: z.string().nullable().optional(),
  delegado_operacion_id: z.string().nullish(), // UUID of DelegadoOperacion
  imp_bruto: z.coerce.number(),
  fecha_revision: z.string().nullish(),
  numero_revision: z.coerce.number().nullish(),
  total_liquidacion: z.coerce.number().nullish(),
  sub_total_liquidacion: z.coerce.number().nullish(),
  renta_cip: z.coerce.number().nullish(), // 25% CIP — per item
  aporte_codemu: z.coerce.number().nullish(), // 5% — per item
  fondo_comun: z.coerce.number().nullish(), // 10% — per item
  neto_honorario: z.coerce.number().nullish(), // per item
  numero_rh: z.string().nullish(),
  periodo: z.coerce.number().int().nullish(),
  mes: z.coerce.number().int().nullish(),
  dictamen_revision: z.string().nullish(),
  fecha_presentacion: z.string().nullish(),
  // Specific liquidation numero (e.g. Edificaciones numero)
  liquidacion_especifica_numero: z.coerce.number().int().nullish(),
  // Active comprobante for this liquidation
  comprobante_activo: LiquidacionComprobanteMinimalSchema.nullish(),
  /** PO quotation strategy (only the PO engine; null for M2) */
  estrategia_cotizacion: z.string().nullish(),
  /** Authoritative final total (only TOTAL_EXPLICITO) */
  total_explicito: z.coerce.number().nullish(),
});

export const RHDelegadoDelegadoMinimalSchema = z.object({
  id: z.string(),
  nombre_completo: z.string(),
  cip: z.string(),
});

export const RHDelegadoCotizarSchema = z.object({
  delegado: RHDelegadoDelegadoMinimalSchema,
  periodo: z.number().int().nullish(),
  mes: z.number().int().nullish(),
  items: z.array(RHDelegadoCotizarItemSchema),
  totales: RHDelegadoTotalesSchema,
  variables_calculo: RHDelegadoVariablesCalculoSchema,
});

export const RHDelegadoCotizarResponseSchema = apiResponseSchema(
  RHDelegadoCotizarSchema,
);

// ── PATCH (sincronización del conjunto final) ─────────────────────────────────
// Endpoint: PATCH /finanzas/recibos-delegados/{rh_id}
//
// El array `items` ES el conjunto final de detalles del recibo:
//   - item CON `detalle_id` → la fila persistida se CONSERVA (recalculada).
//   - item SIN `detalle_id` → la fila se AGREGA al recibo.
//   - filas persistidas ausentes del payload → se RETIRAN.
//
// La metadata de una fila retenida puede editarse cuando la asignación no está
// compartida por otro RH. `null` limpia los campos opcionales.
export const RHDelegadoActualizarItemInSchema = z.object({
  liquidacion_general_id: z.string(), // UUID string de la liquidación seleccionada
  especialidad_revision_id: z.string(), // UUID string de la especialidad de revisión
  /** UUID del DetalleHonorarioDelegado persistido — conserva la fila. */
  detalle_id: z.string().optional(),
  numero_rh: z.string().nullish(),
  periodo: z.number().int().nullish(),
  mes: z.number().int().min(1).max(12).nullish(),
  dictamen_revision: z.string().nullish(),
  fecha_presentacion: z.string().nullish(), // ISO date string
  fecha_revision: z.string().nullish(), // ISO date string
  /**
   * Expediente deseado de la LiquidacionGeneral de este item.
   *
   * Viaja DENTRO del payload del RH: el backend lo persiste en la MISMA
   * transacción que la mutación del RH (todo o nada). "" = limpiar; ausente =
   * sin cambio.
   */
  expediente: z.string().optional(),
});

export const RHDelegadoActualizarInSchema = z.object({
  cip: z.string(),
  periodo: z.number().int().min(2000).max(2100),
  mes: z.number().int().min(1).max(12),
  delegado_operacion_id: z.string(), // UUID string de la DelegadoOperacion del recibo
  items: z.array(RHDelegadoActualizarItemInSchema),
});

// ── DelegadoOperacion (from GET /delegados/operatividades) ────────────────────────
export const DelegadoOperacionSchema = z.object({
  id: z.string(), // UUID
  municipalidad_id: z.string(), // UUID
  municipalidad_nombre: z.string(),
  tipo_liquidacion_id: z.string().nullish(), // UUID or null (wildcard)
  tipo_liquidacion_codigo: z.string().nullish(),
  tipo_liquidacion_nombre: z.string().nullish(),
  especialidad_id: z.string(), // UUID
  especialidad_nombre: z.string(),
  tipo: z.string(), // TITULAR or ALTERNO
  periodo_inicio: z.string().nullish(), // ISO date
  periodo_fin: z.string().nullish(), // ISO date
  es_vigente: z.boolean(),
});

export type DelegadoOperacion = z.infer<typeof DelegadoOperacionSchema>;

export const DelegadoOperatividadesSchema = z.object({
  delegado_id: z.string(),
  cip: z.string(),
  nombre_completo: z.string(),
  operatividades: z.array(DelegadoOperacionSchema),
});

export type DelegadoOperatividades = z.infer<
  typeof DelegadoOperatividadesSchema
>;

export const DelegadoOperatividadesResponseSchema = apiResponseSchema(
  DelegadoOperatividadesSchema,
);

// ── Types ──────────────────────────────────────────────────────────────────────
export type RHDelegadoCotizarIn = z.infer<typeof RHDelegadoCotizarInSchema>;
export type RHDelegadoCotizarItemIn = z.infer<
  typeof RHDelegadoCotizarItemInSchema
>;
export type RHDelegadoActualizarIn = z.infer<
  typeof RHDelegadoActualizarInSchema
>;
export type RHDelegadoActualizarItemIn = z.infer<
  typeof RHDelegadoActualizarItemInSchema
>;
export type RHDelegadoCotizar = z.infer<typeof RHDelegadoCotizarSchema>;
export type RHDelegadoTotales = z.infer<typeof RHDelegadoTotalesSchema>;
export type LiquidacionComprobanteMinimal = z.infer<
  typeof LiquidacionComprobanteMinimalSchema
>;
export type DelegadoCandidatasPaginated = z.infer<
  typeof DelegadoCandidatasPaginatedSchema
>;
