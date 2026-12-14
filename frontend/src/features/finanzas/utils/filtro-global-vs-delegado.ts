/**
 * Exclusión mutua entre el filtro PARTICULAR (CIP del delegado) y los
 * filtros GLOBALES (municipalidad, tipo de liquidación).
 *
 * Son paradigmas excluyentes, no acumulables:
 *   - "este ingeniero"  → CIP del delegado (particular)
 *   - "todo el conjunto" → municipalidad / tipo de liquidación (globales)
 *
 * La regla vive en la UI, NO en el dominio: el backend COMBINA (AND) todos
 * los filtros que recibe y devuelve un array vacío cuando no hay
 * coincidencias ("no hay datos" no es un error).
 *
 * Unidireccional: un filtro global borra el CIP; el CIP NUNCA borra ni
 * bloquea los globales, porque un mismo delegado puede tener operatividades en
 * varias municipalidades y en varios tipos de liquidación.
 *
 * El campo del CIP NO se bloquea: sigue editable.
 */

/** Filtros del RH de Delegados sujetos a la regla de exclusión. */
export interface FiltrosRhDelegado {
  /** Filtro particular: el CIP del delegado. */
  delegado_cip?: string;
  /** Filtro global: la municipalidad. */
  municipalidad_id?: string;
  /** Filtro global: el tipo de liquidación. */
  tipo_liquidacion_codigo?: string;
}

/**
 * ¿Hay algún filtro global activo (municipalidad o tipo de liquidación)?
 *
 * Si lo hay, el campo "CIP del Delegado" queda bloqueado y vacío.
 */
export function tieneFiltroGlobal(filtros: FiltrosRhDelegado): boolean {
  return Boolean(filtros.municipalidad_id || filtros.tipo_liquidacion_codigo);
}

/**
 * Aplica la exclusión: si hay un filtro global activo, el CIP del delegado
 * se descarta (y por tanto sale de la query).
 *
 * Es idempotente y no muta el objeto recibido.
 */
export function aplicarExclusionGlobalVsDelegado<T extends FiltrosRhDelegado>(
  filtros: T,
): Omit<T, "delegado_cip"> | T {
  if (!tieneFiltroGlobal(filtros)) return filtros;
  if (!filtros.delegado_cip) return filtros;
  const { delegado_cip: _descartado, ...resto } = filtros;
  return resto;
}
