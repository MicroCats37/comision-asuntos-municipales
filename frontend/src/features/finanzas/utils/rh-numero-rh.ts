/**
 * Utilidades de UI para el `numero_rh` del RH mensual de Delegado.
 *
 * `numero_rh` es un campo OPCIONAL (la asignación lo acepta vacío y el backend
 * no lo exige). La numeración "1, 2, 3, 4…" es únicamente una COMODIDAD de
 * frontend: cuando el usuario marca una asignación nueva y el campo está
 * vacío, se le propone el siguiente ordinal disponible.
 *
 * Reglas:
 *  - el valor sigue siendo editable y se puede dejar en blanco (válido);
 *  - los valores ya escritos (persistidos o editados) nunca se sobrescriben;
 *  - quitar una fila NO renumera a las que quedan;
 *  - la propuesta se calcula en el momento de añadir la fila.
 */

/** `true` si el `numero_rh` está vacío (null, undefined o solo espacios). */
export function esNumeroRhVacio(valor: string | null | undefined): boolean {
  return valor == null || valor.trim() === "";
}

/**
 * Interpreta un `numero_rh` como ORDINAL numérico.
 *
 * `numero_rh` es texto: "12" es un ordinal, "RH-001" es una ETIQUETA y "" no
 * es un valor. Devuelve `null` para todo lo que no sea un entero positivo
 * ("0" se considera ordinal, es un número válido aunque no se use).
 */
export function ordinalNumeroRh(
  valor: string | null | undefined,
): number | null {
  if (valor == null) return null;
  const texto = valor.trim();
  if (!/^\d+$/.test(texto)) return null;
  const numero = Number(texto);
  return Number.isSafeInteger(numero) ? numero : null;
}

/**
 * Ordena ascendentemente por `numero_rh` con desempate ESTABLE.
 *
 * Es el ÚNICO ordenador canónico del `numero_rh` en el frontend: lo usan la
 * tabla de la card, el aplanado del Excel y la selección de edición, para que
 * las tres vistas nunca diverjan.
 *
 * Reglas:
 *  1. los ordinales numéricos van primero, de menor a mayor;
 *  2. las etiquetas ("RH-001") y los vacíos van al final;
 *  3. dentro de un mismo grupo el orden es estable: se conserva el orden
 *     original de los empatados. Si se entrega `getDesempate`, ese valor
 *     numérico decide el desempate y, si tampoco empata, se recurre al orden
 *     original.
 *
 * Con `opciones.invertido` se devuelve el orden espejado (volteado), que es
 * lo que permite al usuario imprimir el recibo en sentido inverso.
 */
export function ordenarPorNumeroRh<T>(
  items: readonly T[],
  getNumeroRh: (item: T) => string | null | undefined,
  getDesempate?: (item: T) => number | null | undefined,
  opciones?: { invertido?: boolean },
): T[] {
  const entradas = items.map((item, index) => ({
    item,
    index,
    ordinal: ordinalNumeroRh(getNumeroRh(item)),
  }));

  const desempate = (
    a: (typeof entradas)[number],
    b: (typeof entradas)[number],
  ) => {
    if (getDesempate) {
      const valorA = getDesempate(a.item);
      const valorB = getDesempate(b.item);
      if (valorA !== valorB) {
        if (valorA == null) return 1;
        if (valorB == null) return -1;
        return valorA - valorB;
      }
    }
    return a.index - b.index;
  };

  const ordenados = entradas
    .sort((a, b) => {
      if (a.ordinal === null && b.ordinal === null) return desempate(a, b);
      if (a.ordinal === null) return 1;
      if (b.ordinal === null) return -1;
      if (a.ordinal !== b.ordinal) return a.ordinal - b.ordinal;
      return desempate(a, b);
    })
    .map((entrada) => entrada.item);

  return opciones?.invertido ? [...ordenados].reverse() : ordenados;
}

/**
 * Propone el siguiente ordinal a partir de los valores ya seleccionados.
 *
 * Se toma el MAYOR entero positivo válido entre los valores actuales y se
 * devuelve ese número + 1 (string). Si no hay ningún entero positivo válido,
 * propone "1".
 *
 * Los valores no numéricos (p. ej. "RH-001") se ignoran para el cálculo: son
 * etiquetas, no ordinales.
 *
 * @param valores - Valores `numero_rh` de las filas ya seleccionadas.
 * @returns El ordinal sugerido como string (ej. "1", "2", "3").
 */
export function siguienteNumeroRhSugerido(
  valores: Array<string | null | undefined>,
): string {
  let maximo = 0;

  for (const valor of valores) {
    if (esNumeroRhVacio(valor)) continue;
    const numero = Number(valor?.trim());
    if (!Number.isInteger(numero) || numero <= 0) continue;
    if (numero > maximo) maximo = numero;
  }

  return String(maximo + 1);
}
