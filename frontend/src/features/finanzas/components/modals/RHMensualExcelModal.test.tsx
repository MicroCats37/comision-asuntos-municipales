/**
 * RHMensualExcelModal — filtro por tipo de liquidación en la exportación.
 *
 * El filtro por tipo es DELEGATED-ONLY: los inspectores usan INSPECCION_OBRA y
 * su propio endpoint, así que el selector no aparece en esa variante.
 *
 * Regla de exclusión: un filtro global (municipalidad o tipo) borra el CIP
 * del delegado, pero NO lo bloquea.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";

vi.mock("@/features/liquidaciones/hooks/useMunicipalidades", () => ({
  useMunicipalidades: () => ({
    data: [
      { id: "muni-1", codigo: "M001", nombre: "Miraflores" },
      { id: "muni-2", codigo: "M002", nombre: "San Isidro" },
    ],
    isLoading: false,
  }),
}));

vi.mock("@/features/finanzas/hooks/useRecibosDelegados", () => ({
  useRecibosDelegados: () => ({
    items: [],
    total: 0,
    isLoading: false,
    isError: false,
  }),
}));

vi.mock("@/features/finanzas/hooks/useRecibosInspectores", () => ({
  useRecibosInspectores: () => ({
    items: [],
    total: 0,
    isLoading: false,
    isError: false,
  }),
}));

import { RHMensualExcelModal } from "./RHMensualExcelModal";

/** Radix llama a `scrollIntoView`, que jsdom no implementa. */
beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

function renderizar(variante: "delegados" | "inspectores") {
  render(
    <RHMensualExcelModal open onOpenChange={vi.fn()} variante={variante} />,
  );
}

async function elegir(etiqueta: string, opcion: RegExp) {
  fireEvent.click(screen.getByLabelText(etiqueta));
  const element = await screen.findByRole("option", { name: opcion });
  fireEvent.click(element);
}

describe("RHMensualExcelModal — filtro por tipo de liquidación", () => {
  it("en la variante de DELEGADOS ofrece el selector de tipo", () => {
    renderizar("delegados");

    expect(screen.getByLabelText("Tipo de Liquidación")).toBeInTheDocument();
  });

  it("en la variante de INSPECTORES NO ofrece el selector de tipo", () => {
    renderizar("inspectores");

    expect(
      screen.queryByLabelText("Tipo de Liquidación"),
    ).not.toBeInTheDocument();
    // La municipalidad tampoco (los inspectores no la manejan).
    expect(screen.queryByLabelText("Municipalidad")).not.toBeInTheDocument();
  });

  it("ofrece los 5 tipos de liquidación de delegado", async () => {
    renderizar("delegados");

    fireEvent.click(screen.getByLabelText("Tipo de Liquidación"));
    const opciones = await screen.findAllByRole("option");

    expect(opciones).toHaveLength(5);
    expect(opciones.some((o) => /Inspección/i.test(o.textContent ?? ""))).toBe(
      false,
    );
  });
});

describe("RHMensualExcelModal — exclusión con el CIP del delegado", () => {
  it("el campo del CIP NO se bloquea", () => {
    renderizar("delegados");

    expect(screen.getByLabelText("CIP del Delegado")).not.toBeDisabled();
  });

  it("elegir un tipo de liquidación BORRA el CIP del delegado", async () => {
    renderizar("delegados");

    const cip = screen.getByLabelText("CIP del Delegado") as HTMLInputElement;
    fireEvent.change(cip, { target: { value: "118318" } });
    expect(cip.value).toBe("118318");

    await elegir("Tipo de Liquidación", /Edificación/i);

    await waitFor(() => {
      expect(
        (screen.getByLabelText("CIP del Delegado") as HTMLInputElement).value,
      ).toBe("");
    });
    expect(screen.getByLabelText("CIP del Delegado")).not.toBeDisabled();
  });

  it("elegir una municipalidad BORRA el CIP del delegado", async () => {
    renderizar("delegados");

    const cip = screen.getByLabelText("CIP del Delegado") as HTMLInputElement;
    fireEvent.change(cip, { target: { value: "118318" } });

    await elegir("Municipalidad", /Miraflores/i);

    await waitFor(() => {
      expect(
        (screen.getByLabelText("CIP del Delegado") as HTMLInputElement).value,
      ).toBe("");
    });
  });
});
