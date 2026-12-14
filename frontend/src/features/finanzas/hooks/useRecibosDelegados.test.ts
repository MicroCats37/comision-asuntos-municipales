/**
 * useRecibosDelegados — params y queryKey del listado de RH Delegados.
 *
 * El filtro por tipo de liquidación viaja como `tipo_liquidacion_codigo` y
 * forma parte del queryKey: si no estuviera, el cache serviría páginas stale
 * al alternar entre tipos.
 */
import { describe, expect, it, vi } from "vitest";

type Captured = {
  queryKey?: unknown[];
  params?: Record<string, unknown>;
};

const captured: Captured = {};

vi.mock("@/hooks", () => ({
  useApiQuery: (props: Captured) => {
    captured.queryKey = props.queryKey;
    captured.params = props.params;
    return {
      data: {
        data: { items: [], total: 0, page: 1, page_size: 10, total_pages: 1 },
      },
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    };
  },
}));

import { useRecibosDelegados } from "./useRecibosDelegados";

/** Params que el hook envió en la última invocación. */
function paramsCapturados(): Record<string, unknown> {
  return captured.params ?? {};
}

describe("useRecibosDelegados — filtro por tipo de liquidación", () => {
  it("envía tipo_liquidacion_codigo al endpoint", () => {
    captured.queryKey = undefined;

    useRecibosDelegados({
      page: 1,
      pageSize: 10,
      tipoLiquidacionCodigo: "EDIFICACION",
    });

    expect(paramsCapturados().tipo_liquidacion_codigo).toBe("EDIFICACION");
  });

  it("omite el param cuando no hay tipo seleccionado", () => {
    useRecibosDelegados({ page: 1, pageSize: 10 });

    expect(paramsCapturados()).not.toHaveProperty("tipo_liquidacion_codigo");
  });

  it("el queryKey incluye el tipo: sin cache stale", () => {
    captured.queryKey = undefined;

    useRecibosDelegados({
      page: 1,
      pageSize: 10,
      tipoLiquidacionCodigo: "TALUDES",
    });

    expect(captured.queryKey).toContain("TALUDES");
  });

  it("conserva los demás filtros en el query", () => {
    useRecibosDelegados({
      page: 2,
      pageSize: 20,
      delegadoCip: "118318",
      municipalidadId: "muni-1",
      periodo: 2026,
      mes: 11,
      tipoLiquidacionCodigo: "EDIFICACION",
    });

    expect(paramsCapturados()).toMatchObject({
      page: 2,
      page_size: 20,
      delegado_cip: "118318",
      municipalidad_id: "muni-1",
      periodo: 2026,
      mes: 11,
      tipo_liquidacion_codigo: "EDIFICACION",
    });
  });
});
