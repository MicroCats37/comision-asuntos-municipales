/**
 * Exclusión global vs. particular (municipalidad / tipo vs. CIP del delegado).
 *
 * Cubre la regla de los dos modales de filtro de RH Delegados:
 *   - un filtro GLOBAL (municipalidad o tipo) borra el CIP del delegado
 *   - el CIP NUNCA borra ni bloquea los filtros globales
 *   - sin filtro global, nada se toca
 */
import { describe, expect, it } from "vitest";
import {
  aplicarExclusionGlobalVsDelegado,
  tieneFiltroGlobal,
} from "./filtro-global-vs-delegado";

describe("tieneFiltroGlobal", () => {
  it("no hay filtro global sin municipalidad ni tipo", () => {
    expect(tieneFiltroGlobal({})).toBe(false);
    expect(tieneFiltroGlobal({ delegado_cip: "118318" })).toBe(false);
  });

  it("la municipalidad es un filtro global", () => {
    expect(tieneFiltroGlobal({ municipalidad_id: "muni-1" })).toBe(true);
  });

  it("el tipo de liquidación es un filtro global", () => {
    expect(tieneFiltroGlobal({ tipo_liquidacion_codigo: "EDIFICACION" })).toBe(
      true,
    );
  });
});

describe("aplicarExclusionGlobalVsDelegado", () => {
  it("sin filtro global devuelve los filtros tal cual", () => {
    const filtros = { delegado_cip: "118318", periodo: 2026, mes: 11 };

    const resultado = aplicarExclusionGlobalVsDelegado(filtros);

    expect(resultado).toEqual(filtros);
  });

  it("con municipalidad descarta el CIP del delegado", () => {
    const resultado = aplicarExclusionGlobalVsDelegado({
      delegado_cip: "118318",
      municipalidad_id: "muni-1",
    });

    expect(resultado).not.toHaveProperty("delegado_cip");
    expect(resultado).toHaveProperty("municipalidad_id", "muni-1");
  });

  it("con tipo de liquidación descarta el CIP del delegado", () => {
    const resultado = aplicarExclusionGlobalVsDelegado({
      delegado_cip: "118318",
      tipo_liquidacion_codigo: "EDIFICACION",
    });

    expect(resultado).not.toHaveProperty("delegado_cip");
    expect(resultado).toHaveProperty("tipo_liquidacion_codigo", "EDIFICACION");
  });

  it("el CIP del delegado NUNCA borra los filtros globales", () => {
    const resultado = aplicarExclusionGlobalVsDelegado({
      delegado_cip: "118318",
      municipalidad_id: "muni-1",
      tipo_liquidacion_codigo: "EDIFICACION",
    });

    expect(resultado).not.toHaveProperty("delegado_cip");
    expect(resultado).toHaveProperty("municipalidad_id", "muni-1");
    expect(resultado).toHaveProperty("tipo_liquidacion_codigo", "EDIFICACION");
  });

  it("conserva los demás filtros (periodo, mes)", () => {
    const resultado = aplicarExclusionGlobalVsDelegado({
      delegado_cip: "118318",
      municipalidad_id: "muni-1",
      periodo: 2026,
      mes: 11,
    });

    expect(resultado).toHaveProperty("periodo", 2026);
    expect(resultado).toHaveProperty("mes", 11);
  });

  it("no muta el objeto recibido", () => {
    const filtros = { delegado_cip: "118318", municipalidad_id: "muni-1" };

    aplicarExclusionGlobalVsDelegado(filtros);

    expect(filtros.delegado_cip).toBe("118318");
  });
});
