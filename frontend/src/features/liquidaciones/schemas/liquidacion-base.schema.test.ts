/**
 * Contrato del bloque `entidad` del proyecto en la salida de liquidaciones.
 *
 * El backend expone `proyecto.entidad: null` cuando el proyecto no tiene
 * identidad completa (registros legacy con número de documento o razón social
 * incompletos). La capa de presentación debe tolerarlo SIN inventar
 * placeholders y sin romper la validación de la respuesta.
 */
import { describe, expect, it } from "vitest";
import { ProyectoOutputSchema } from "./liquidacion-base.schema";

const proyectoBase = {
  id: "11111111-1111-4111-8111-111111111111",
  nombre_propietario: "Propietario Test SAC",
  direccion: "Av. Test 123",
  urbanizacion: null,
  distrito: null,
};

describe("ProyectoOutputSchema — entidad legacy incompleta", () => {
  it("admite `entidad: null` (proyecto legacy sin identidad completa)", () => {
    const resultado = ProyectoOutputSchema.safeParse({
      ...proyectoBase,
      entidad: null,
    });

    expect(resultado.success).toBe(true);
    expect(resultado.data?.entidad).toBeNull();
  });

  it("admite `tipo_documento: null` sin romper la validación", () => {
    const resultado = ProyectoOutputSchema.safeParse({
      ...proyectoBase,
      entidad: {
        tipo_documento: null,
        numero_documento: "20456789012",
        razon_social: "Propietario Test SAC",
      },
    });

    expect(resultado.success).toBe(true);
    expect(resultado.data?.entidad?.tipo_documento).toBeNull();
  });

  it("expone la entidad completa con sus tres campos", () => {
    const resultado = ProyectoOutputSchema.safeParse({
      ...proyectoBase,
      entidad: {
        tipo_documento: "RUC",
        numero_documento: "20456789012",
        razon_social: "Propietario Test SAC",
      },
    });

    expect(resultado.success).toBe(true);
    expect(resultado.data?.entidad).toEqual({
      tipo_documento: "RUC",
      numero_documento: "20456789012",
      razon_social: "Propietario Test SAC",
    });
  });

  it("rechaza una entidad sin número de documento (contrato roto)", () => {
    const resultado = ProyectoOutputSchema.safeParse({
      ...proyectoBase,
      entidad: {
        tipo_documento: "RUC",
        numero_documento: null,
        razon_social: "Propietario Test SAC",
      },
    });

    expect(resultado.success).toBe(false);
  });
});
