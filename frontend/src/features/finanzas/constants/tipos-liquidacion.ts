/**
 * Tipos de liquidación disponibles para el RH de Delegados.
 *
 * Es el MISMO conjunto que el backend soporta en el RH del Delegado
 * Operativo (`backend/modules/finanzas/domain/services/finanzas_core_service.py`):
 *   - estrategia "detail" (Porcentaje de Obra): EDIFICACION, IMPACTO_VIAL, TALUDES
 *   - estrategia "direct" (Por Metro Cuadrado): HABILITACION_URBANA, MECANICA_SUELOS
 *
 * INSPECCION_OBRA NO aplica: es el flujo de inspectores y su endpoint es otro.
 * Exponerlo en el selector de delegados sería ofrecer un filtro que nunca
 * devuelve filas.
 */
export interface TipoLiquidacionDelegado {
  codigo: string;
  label: string;
}

export const TIPOS_LIQUIDACION_DELEGADO: TipoLiquidacionDelegado[] = [
  { codigo: "EDIFICACION", label: "Edificación" },
  { codigo: "HABILITACION_URBANA", label: "Habilitación Urbana" },
  { codigo: "MECANICA_SUELOS", label: "Mecánica de Suelos" },
  { codigo: "IMPACTO_VIAL", label: "Impacto Vial" },
  { codigo: "TALUDES", label: "Taludes" },
];

/** Códigos válidos de tipo de liquidación para un RH de delegado. */
export const TIPOS_LIQUIDACION_DELEGADO_CODIGOS: string[] =
  TIPOS_LIQUIDACION_DELEGADO.map((tipo) => tipo.codigo);

/**
 * Label legible de un tipo de liquidación de delegado.
 *
 * Devuelve `null` si el código no existe (o es null) para que el caller
 * decida qué pintar. Los operatividades "wildcard" (sin tipo asignado)
 * devuelven null: no son un tipo, son "todos los tipos".
 */
export function labelTipoLiquidacionDelegado(
  codigo: string | null | undefined,
): string | null {
  if (!codigo) return null;
  return (
    TIPOS_LIQUIDACION_DELEGADO.find((tipo) => tipo.codigo === codigo)?.label ??
    null
  );
}
