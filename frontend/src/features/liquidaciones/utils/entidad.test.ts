/**
 * Rehidratación de la identidad de la ENTIDAD en el formulario.
 *
 * El backend expone `proyecto.entidad: null` cuando el proyecto no tiene
 * identidad completa. El formulario debe rehidratar con defaults VACÍOS: no
 * se inventa un tipo de documento ("RUC") ni una razón social.
 */
import { describe, expect, it } from "vitest";
import {
  formatearDocumentoEntidad,
  hidratarEntidadDesdeProyecto,
} from "./entidad";

describe("hidratarEntidadDesdeProyecto — sin inventar placeholders", () => {
  it("una entidad ausente rehidrata con todos los campos vacíos", () => {
    const resultado = hidratarEntidadDesdeProyecto({ entidad: null });

    expect(resultado).toEqual({
      entidad_tipo_documento: "",
      entidad_numero_documento: "",
      entidad_razon_social: "",
    });
  });

  it("un proyecto ausente rehidrata con todos los campos vacíos", () => {
    expect(hidratarEntidadDesdeProyecto(null)).toEqual({
      entidad_tipo_documento: "",
      entidad_numero_documento: "",
      entidad_razon_social: "",
    });
    expect(hidratarEntidadDesdeProyecto(undefined)).toEqual({
      entidad_tipo_documento: "",
      entidad_numero_documento: "",
      entidad_razon_social: "",
    });
  });

  it("NO presupone RUC cuando la entidad está ausente", () => {
    // Regresión: la rehidratación anterior caía en "RUC" por defecto, que
    // además se enviaba como tipo de documento al guardar.
    expect(
      hidratarEntidadDesdeProyecto({ entidad: null }).entidad_tipo_documento,
    ).toBe("");
  });

  it("una entidad completa se rehidrata con sus tres campos", () => {
    const resultado = hidratarEntidadDesdeProyecto({
      entidad: {
        tipo_documento: "RUC",
        numero_documento: "20456789012",
        razon_social: "Propietario Test SAC",
      },
    });

    expect(resultado).toEqual({
      entidad_tipo_documento: "RUC",
      entidad_numero_documento: "20456789012",
      entidad_razon_social: "Propietario Test SAC",
    });
  });

  it("un tipo de documento legacy (SIN_DOCUMENTO) rehidrata vacío", () => {
    const resultado = hidratarEntidadDesdeProyecto({
      entidad: {
        tipo_documento: "SIN_DOCUMENTO",
        numero_documento: "00000000",
        razon_social: "Propietario Test SAC",
      },
    });

    expect(resultado.entidad_tipo_documento).toBe("");
    expect(resultado.entidad_numero_documento).toBe("00000000");
  });

  it("un tipo de documento nulo rehidrata vacío", () => {
    const resultado = hidratarEntidadDesdeProyecto({
      entidad: {
        tipo_documento: null,
        numero_documento: "20456789012",
        razon_social: "Propietario Test SAC",
      },
    });

    expect(resultado.entidad_tipo_documento).toBe("");
  });

  it("una identidad incompleta deja vacío el dato que falta", () => {
    const resultado = hidratarEntidadDesdeProyecto({
      entidad: {
        tipo_documento: "RUC",
        numero_documento: null,
        razon_social: null,
      },
    });

    expect(resultado).toEqual({
      entidad_tipo_documento: "RUC",
      entidad_numero_documento: "",
      entidad_razon_social: "",
    });
  });
});

describe("formatearDocumentoEntidad — sin renderizar nulos", () => {
  it("une tipo y número cuando ambos existen", () => {
    expect(
      formatearDocumentoEntidad({
        tipo_documento: "RUC",
        numero_documento: "20456789012",
      }),
    ).toBe("RUC 20456789012");
  });

  it("omite el tipo de documento nulo en vez de renderizar 'null'", () => {
    expect(
      formatearDocumentoEntidad({
        tipo_documento: null,
        numero_documento: "20456789012",
      }),
    ).toBe("20456789012");
  });

  it("devuelve cadena vacía cuando no hay entidad", () => {
    expect(formatearDocumentoEntidad(null)).toBe("");
    expect(formatearDocumentoEntidad(undefined)).toBe("");
  });
});
