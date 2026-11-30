/**
 * Rehidratación de la identidad de la ENTIDAD desde la liquidación persistida.
 *
 * Contrato backend (`ProyectoOutput.entidad`):
 *   - `entidad: null` cuando el proyecto NO tiene identidad completa. Los
 *     registros legacy pueden tener el número de documento o la razón social
 *     incompletos (por ejemplo `SIN_DOCUMENTO`/`00000000` sin razón social) y
 *     el backend NO inventa placeholders: expone `null`.
 *   - `entidad: { tipo_documento, numero_documento, razon_social }` cuando la
 *     identidad está completa. `tipo_documento` puede viajar `null` (proyectos
 *     sin tipo de documento en el snapshot legacy).
 *
 * En el FORMULARIO la identidad ausente se rehidrata con defaults VACÍOS: no
 * se inventa un tipo de documento ("RUC") ni una razón social. El usuario ve
 * el campo en blanco y lo completa; el smart field de entidad sólo precarga
 * lo que el backend realmente devolvió.
 */

/** Tipo de documento admitido por el formulario (el enum real es RUC/DNI). */
export type EntidadTipoDocumento = "RUC" | "DNI" | "";

/** Forma mínima del proyecto que la rehidratación necesita leer. */
export interface EntidadProyectoLike {
  entidad?: {
    tipo_documento?: string | null;
    numero_documento?: string | null;
    razon_social?: string | null;
  } | null;
}

/** Defaults de formulario derivados de la entidad persistida. */
export interface EntidadHidratarResultado {
  entidad_tipo_documento: EntidadTipoDocumento;
  entidad_numero_documento: string;
  entidad_razon_social: string;
}

/**
 * Rehidrata los campos de entidad del formulario desde el proyecto persistido.
 *
 * - `entidad` ausente (`null`/`undefined`) → todos los campos vacíos.
 * - `tipo_documento` que no sea RUC/DNI (por ejemplo `SIN_DOCUMENTO`) → vacío.
 * - Número de documento o razón social ausentes → string vacío.
 */
export function hidratarEntidadDesdeProyecto(
  proyecto: EntidadProyectoLike | null | undefined,
): EntidadHidratarResultado {
  const entidad = proyecto?.entidad ?? null;

  const tipoDocumento = entidad?.tipo_documento;
  const entidad_tipo_documento: EntidadTipoDocumento =
    tipoDocumento === "RUC" || tipoDocumento === "DNI" ? tipoDocumento : "";

  return {
    entidad_tipo_documento,
    entidad_numero_documento: entidad?.numero_documento ?? "",
    entidad_razon_social: entidad?.razon_social ?? "",
  };
}

/**
 * Etiqueta de documento para presentación ("RUC 20123456789").
 *
 * Filtra los tramos vacíos: un `tipo_documento` null no debe renderizarse
 * como la cadena "null".
 */
export function formatearDocumentoEntidad(
  entidad:
    | {
        tipo_documento?: string | null;
        numero_documento?: string | null;
      }
    | null
    | undefined,
): string {
  if (!entidad) return "";
  return [entidad.tipo_documento, entidad.numero_documento]
    .filter((parte): parte is string => Boolean(parte?.trim()))
    .join(" ");
}
