/**
 * Contrato del LISTADO de Edificaciones ante proyectos legacy sin identidad
 * de entidad completa.
 *
 * El endpoint `GET /liquidaciones/edificaciones/` devolvía 422 cuando el
 * proyecto no tenía razón social. El backend ahora expone
 * `proyecto.entidad: null`; este test fija que la respuesta se parsea sin
 *PLACEHOLDERS inventados y sin romper el listado.
 */
import { describe, expect, it } from "vitest";
import { liquidacionEdificacionesListItemSchema } from "./liquidacion-edificaciones.schema";

const liquidacionGeneralBase = {
  id: "11111111-1111-4111-8111-111111111111",
  fecha_registro: "2026-01-15T10:00:00",
  numero_revision: 1,
  sub_total: 1000,
  total: 1180,
  municipalidad: null,
  usuario_creador: null,
  proyecto: {
    id: "22222222-2222-4222-8222-222222222222",
    nombre_propietario: "Propietario Test SAC",
    direccion: "Av. Test 123",
    urbanizacion: null,
    distrito: null,
  },
};

const itemBase = {
  liquidacion_general: liquidacionGeneralBase,
  liquidacion_especifica: {
    id: "33333333-3333-4333-8333-333333333333",
    numero: 2,
  },
  liquidacion_tipo: {
    id: "33333333-3333-4333-8333-333333333333",
    valor_declarado: 100000,
    porcentaje_liquidacion: 0.001,
    porcentaje_minimo_uit: 0.1,
    derecho_aplicado_id: null,
    detalles: [],
  },
};

describe("liquidacionEdificacionesListItemSchema — entidad legacy incompleta", () => {
  it("parsea un item con `proyecto.entidad: null`", () => {
    const resultado = liquidacionEdificacionesListItemSchema.safeParse({
      ...itemBase,
      liquidacion_general: {
        ...liquidacionGeneralBase,
        proyecto: { ...liquidacionGeneralBase.proyecto, entidad: null },
      },
    });

    expect(resultado.success).toBe(true);
    expect(resultado.data?.liquidacion_general.proyecto.entidad).toBeNull();
  });

  it("parsea un item con `tipo_documento: null` dentro de la entidad", () => {
    const resultado = liquidacionEdificacionesListItemSchema.safeParse({
      ...itemBase,
      liquidacion_general: {
        ...liquidacionGeneralBase,
        proyecto: {
          ...liquidacionGeneralBase.proyecto,
          entidad: {
            tipo_documento: null,
            numero_documento: "20456789012",
            razon_social: "Propietario Test SAC",
          },
        },
      },
    });

    expect(resultado.success).toBe(true);
    expect(
      resultado.data?.liquidacion_general.proyecto.entidad?.tipo_documento,
    ).toBeNull();
  });

  it("parsea un item con la entidad completa", () => {
    const resultado = liquidacionEdificacionesListItemSchema.safeParse({
      ...itemBase,
      liquidacion_general: {
        ...liquidacionGeneralBase,
        proyecto: {
          ...liquidacionGeneralBase.proyecto,
          entidad: {
            tipo_documento: "RUC",
            numero_documento: "20456789012",
            razon_social: "Propietario Test SAC",
          },
        },
      },
    });

    expect(resultado.success).toBe(true);
    expect(resultado.data?.liquidacion_general.proyecto.entidad).toEqual({
      tipo_documento: "RUC",
      numero_documento: "20456789012",
      razon_social: "Propietario Test SAC",
    });
  });
});
