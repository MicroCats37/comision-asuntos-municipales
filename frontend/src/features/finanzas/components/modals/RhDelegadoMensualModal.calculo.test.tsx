/**
 * RhDelegadoMensualModal — icono advisory del estado del cálculo de la
 * candidata.
 *
 * Cubre:
 * - la grid de candidatas muestra el icono del estado del cálculo;
 * - las etiquetas humanas las pone el FRONTEND (el backend sólo emite
 *   códigos de máquina);
 * - el icono es ADVISORY: el checkbox sigue habilitado y la candidata se
 *   puede seleccionar igual (nunca bloquea la creación del RH).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

/** Radix Select llama a `scrollIntoView`, que jsdom no implementa. */
beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

/**
 * El Popper de Radix (Tooltip) usa `ResizeObserver`, que jsdom no implementa.
 */
beforeAll(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

const mocks = vi.hoisted(() => ({
  cotizar: vi.fn(),
  refetch: vi.fn(),
}));

vi.mock("@/features/finanzas/hooks/useRHEditDelegadoDetalleRows", () => ({
  useRHEditDelegadoDetalleRows: () => ({
    rowsByDetalleId: new Map<string, unknown>(),
    isLoading: false,
  }),
}));

vi.mock("@/features/finanzas/hooks/useRHDelegadoMensual", () => ({
  useCotizarRHDelegado: () => ({ cotizar: mocks.cotizar, isPending: false }),
  useCrearRHDelegado: () => ({ crear: vi.fn(), isPending: false }),
  useActualizarRHDelegado: () => ({ actualizar: vi.fn(), isPending: false }),
}));

vi.mock("@/features/finanzas/hooks/useCandidatasDelegado", () => ({
  useCandidatasDelegado: () => {
    const items = [
      {
        id: "lg-inconsistente",
        expediente: "EXP-INCONSISTENTE",
        numero_revision: 1,
        sub_total: 5000,
        total: 5900,
        municipalidad_nombre: "Municipalidad Uno",
        tipo_liquidacion: {
          id: "tipo-1",
          codigo: "EDIFICACION",
          nombre: "Edificación",
        },
        especialidad_candidata: { id: "esp-1", nombre: "Arquitectura" },
        tipo_delegado: "TITULAR",
        delegated_operacion_id: "operacion-1",
        liquidacion_especifica_numero: 88,
        calculo: {
          estado: "INCONSISTENTE",
          motivo: "DIFERENCIA_DETALLE",
          estrategia_cotizacion: "NORMAL_SELECCIONADAS",
          diferencias: [
            {
              campo: "detalle_especialidad",
              esperado: 4999,
              registrado: 5000,
              diferencia: -1,
            },
          ],
        },
      },
      {
        id: "lg-normal",
        expediente: "EXP-NORMAL",
        numero_revision: 1,
        sub_total: 4000,
        total: 4720,
        municipalidad_nombre: "Municipalidad Uno",
        tipo_liquidacion: {
          id: "tipo-1",
          codigo: "EDIFICACION",
          nombre: "Edificación",
        },
        especialidad_candidata: { id: "esp-1", nombre: "Arquitectura" },
        tipo_delegado: "TITULAR",
        delegado_operacion_id: "operacion-1",
        liquidacion_especifica_numero: 89,
        calculo: {
          estado: "NORMAL",
          motivo: "OK",
          estrategia_cotizacion: "NORMAL_SELECCIONADAS",
          diferencias: [],
        },
      },
    ];

    return {
      data: {
        delegado: {
          id: "delegado-1",
          cip: "100001",
          dni: "100001",
          nombre_completo: "Delegado Uno",
        },
        items,
        candidatas: items,
        total: items.length,
        page: 1,
        pageSize: 20,
        page_size: 20,
        totalPages: 1,
        total_pages: 1,
      },
      isLoading: false,
      isError: false,
      refetch: mocks.refetch,
    };
  },
}));

vi.mock("@/features/liquidaciones/hooks/useLiquidacionGeneralDetalle", () => ({
  useLiquidacionGeneralDetalle: () => ({ data: undefined, isLoading: false }),
}));

vi.mock(
  "@/features/finanzas/components/fields/DelegadoOperacionSmartField",
  () => ({
    DelegadoOperacionSmartField: ({
      onSelect,
    }: {
      onSelect: (selection: unknown) => void;
    }) => (
      <button
        type="button"
        onClick={() =>
          onSelect({
            id: "operacion-1",
            municipalidad_id: "municipalidad-1",
            municipalidad_nombre: "Municipalidad Uno",
            tipo_liquidacion_id: "tipo-1",
            tipo_liquidacion_codigo: "EDIFICACION",
            tipo_liquidacion_nombre: "Edificación",
            especialidad_id: "esp-1",
            especialidad_nombre: "Arquitectura",
            tipo: "TITULAR",
          })
        }
      >
        Seleccionar operatividad
      </button>
    ),
  }),
);

vi.mock("@/features/liquidaciones/components/detail", () => ({
  composeDetalleSections: () => null,
  getTipoDetalleSection: () => null,
  LiquidacionDetalleModal: () => null,
}));

vi.mock("@/errors", () => ({
  notify: { error: vi.fn(), success: vi.fn() },
}));

import { CalculoEstadoCandidataIcon } from "@/features/finanzas/components/CalculoEstadoCandidataIcon";
import { CALCULO_MOTIVO_VALUES } from "@/features/finanzas/schemas/rh-delegado-mensual.schema";
import { useRHSelectionStore } from "@/features/finanzas/stores/rh-selection.store";
import { RhDelegadoMensualModal } from "./RhDelegadoMensualModal";

/** Lleva el wizard (modo creación) del paso 1 al paso 2. */
async function irAlPasoSeleccion() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <RhDelegadoMensualModal open onOpenChange={vi.fn()} />
    </QueryClientProvider>,
  );

  fireEvent.change(screen.getByLabelText("CIP del Delegado"), {
    target: { value: "100001" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Seleccionar operatividad" }),
  );
  fireEvent.click(screen.getByRole("button", { name: /Buscar Candidatas/ }));

  await waitFor(() =>
    expect(screen.getByText("EXP-INCONSISTENTE")).toBeInTheDocument(),
  );
}

/** Icono advisory del estado del cálculo de una candidata. */
function iconoCalculo(etiqueta: string): HTMLElement {
  const elemento = screen.getByRole("button", { name: new RegExp(etiqueta) });
  if (!(elemento instanceof HTMLElement)) {
    throw new Error("No se encontró el icono del cálculo");
  }
  return elemento;
}

describe("RhDelegadoMensualModal — estado del cálculo de la candidata", () => {
  beforeEach(() => {
    mocks.cotizar.mockReset();
    mocks.refetch.mockReset();
    mocks.refetch.mockResolvedValue(undefined);
    useRHSelectionStore.setState({ selections: {} });
  });

  it("muestra un icono por cada candidata con el estado del cálculo", async () => {
    await irAlPasoSeleccion();

    expect(
      screen.getByRole("button", { name: /Cálculo inconsistente/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Cálculo verificado/ }),
    ).toBeInTheDocument();
  });

  it("el frontend pone la etiqueta humana del motivo", async () => {
    await irAlPasoSeleccion();

    const icono = iconoCalculo("Cálculo inconsistente");

    // El backend sólo emite el código de máquina; la etiqueta es del frontend.
    expect(icono.getAttribute("aria-label")).toContain(
      "El detalle de la especialidad no cuadra con su importe parcial.",
    );
    expect(icono.getAttribute("aria-label")).not.toContain(
      "DIFERENCIA_DETALLE",
    );
  });

  it("el tooltip muestra la diferencia detectada", async () => {
    await irAlPasoSeleccion();

    const icono = iconoCalculo("Cálculo inconsistente");
    fireEvent.pointerMove(icono, { pointerType: "mouse" });

    // Radix duplica el contenido en una copia oculta para lectores de
    // pantalla: se asserta sobre el contenido VISIBLE del tooltip.
    await waitFor(() =>
      expect(
        document.querySelector("[data-slot='tooltip-content']"),
      ).not.toBeNull(),
    );

    const contenido = document.querySelector("[data-slot='tooltip-content']");
    expect(contenido).toHaveTextContent("detalle_especialidad");
    expect(contenido).toHaveTextContent("esperado S/ 4999.00");
    expect(contenido).toHaveTextContent("registrado S/ 5000.00");
    expect(contenido).toHaveTextContent("diferencia S/ -1.00");
    expect(contenido).toHaveTextContent(
      "Aviso informativo: no impide seleccionar la candidata",
    );
  });

  it("el motivo de atribución por especialidad tiene etiqueta humana", () => {
    // El código genérico LEGACY ya no existe: el backend clasifica las
    // liquidaciones importadas con el MISMO clasificador.
    expect(CALCULO_MOTIVO_VALUES).not.toContain("LEGACY");
    expect(CALCULO_MOTIVO_VALUES).toContain(
      "DIFERENCIA_ATRIBUCION_ESPECIALIDAD",
    );

    render(
      <CalculoEstadoCandidataIcon
        calculo={{
          estado: "INCONSISTENTE",
          motivo: "DIFERENCIA_ATRIBUCION_ESPECIALIDAD",
          estrategia_cotizacion: "NORMAL_SELECCIONADAS",
          diferencias: [],
        }}
      />,
    );

    const icono = screen.getByRole("button", { name: /Cálculo inconsistente/ });

    expect(icono.getAttribute("aria-label")).toContain(
      "El importe de la especialidad no corresponde al porcentaje que le corresponde del subtotal.",
    );
    expect(icono.getAttribute("aria-label")).not.toContain(
      "DIFERENCIA_ATRIBUCION_ESPECIALIDAD",
    );
  });

  it("NO bloquea la selección: el checkbox sigue habilitado", async () => {
    await irAlPasoSeleccion();

    const checkbox = document.getElementById("card-lg-inconsistente");
    if (!checkbox) throw new Error("No se encontró la candidata inconsistente");

    expect(checkbox).not.toBeDisabled();
    expect(iconoCalculo("Cálculo inconsistente")).not.toBeDisabled();

    // Y se puede seleccionar con normalidad.
    fireEvent.click(checkbox);

    await waitFor(() =>
      expect(
        document.getElementById("sel-periodo-lg-inconsistente"),
      ).toBeInTheDocument(),
    );
  });
});
