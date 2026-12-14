/**
 * RecibosDelegadosFiltroModal — filtro por tipo de liquidación y la
 * exclusión con el CIP del delegado.
 *
 * Regla (confirmada por el usuario): el filtro GLOBAL (municipalidad o tipo)
 * borra el CIP del delegado, pero NO lo bloquea — el campo sigue editable.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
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

import { RecibosDelegadosFiltroModal } from "./RecibosDelegadosFiltroModal";

/** Radix llama a `scrollIntoView`, que jsdom no implementa. */
beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

function renderizar(onApply = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const Wrapper = ({ children }: { children?: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );

  render(
    <Wrapper>
      <RecibosDelegadosFiltroModal
        open
        onOpenChange={vi.fn()}
        initialFiltros={{}}
        onApply={onApply}
      />
    </Wrapper>,
  );

  return onApply;
}

async function elegir(etiqueta: string, opcion: RegExp) {
  fireEvent.click(screen.getByLabelText(etiqueta));
  const element = await screen.findByRole("option", { name: opcion });
  fireEvent.click(element);
}

describe("RecibosDelegadosFiltroModal — filtro por tipo de liquidación", () => {
  it("ofrece el selector de tipo de liquidación", () => {
    renderizar();

    expect(screen.getByLabelText("Tipo de Liquidación")).toBeInTheDocument();
  });

  it("ofrece los 5 tipos de liquidación de delegado", async () => {
    renderizar();

    fireEvent.click(screen.getByLabelText("Tipo de Liquidación"));
    const opciones = await screen.findAllByRole("option");

    expect(opciones).toHaveLength(5);
    expect(
      screen.getByRole("option", { name: "Edificación" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Habilitación Urbana" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Mecánica de Suelos" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Impacto Vial" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Taludes" })).toBeInTheDocument();
  });

  it("NO ofrece Inspección de Obra (es el flujo de inspectores)", async () => {
    renderizar();

    fireEvent.click(screen.getByLabelText("Tipo de Liquidación"));
    const opciones = await screen.findAllByRole("option");

    expect(opciones.some((o) => /Inspección/i.test(o.textContent ?? ""))).toBe(
      false,
    );
  });
});

describe("RecibosDelegadosFiltroModal — exclusión con el CIP del delegado", () => {
  it("el campo del CIP NO se bloquea", () => {
    renderizar();

    expect(screen.getByLabelText("CIP del Delegado")).not.toBeDisabled();
  });

  it("elegir un tipo de liquidación BORRA el CIP del delegado", async () => {
    renderizar();

    const cip = screen.getByLabelText("CIP del Delegado") as HTMLInputElement;
    fireEvent.change(cip, { target: { value: "118318" } });
    expect(cip.value).toBe("118318");

    await elegir("Tipo de Liquidación", /Edificación/i);

    await waitFor(() => {
      expect(
        (screen.getByLabelText("CIP del Delegado") as HTMLInputElement).value,
      ).toBe("");
    });
    // Sigue editable: la regla borra, no bloquea.
    expect(screen.getByLabelText("CIP del Delegado")).not.toBeDisabled();
  });

  it("elegir una municipalidad BORRA el CIP del delegado", async () => {
    renderizar();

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
