/**
 * DelegadoOperacionSmartField — filtro front-only de operatividades.
 *
 * El wizard "RH Mensual — Importar Candidatas" carga TODAS las operatividades
 * del delegado en el navegador (`GET /delegados/operatividades`, sin
 * paginación). El filtro por tipo de liquidación y municipalidad se resuelve
 * AHÍ MISMO: ninguna request al backend.
 *
 * Reglas:
 *   - el wildcard (operatividad sin tipo) sigue visible con cualquier filtro
 *     de tipo, porque es válida para todos
 *   - la operatividad SELECCIONADA nunca desaparece: el filtro acorta la
 *     lista, no invalida lo que el usuario ya eligió
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";

const { OPERATIVIDADES } = vi.hoisted(() => ({
  OPERATIVIDADES: [
    {
      id: "op-edif-miraflores",
      municipalidad_id: "muni-miraflores",
      municipalidad_nombre: "MIRAFLORES",
      tipo_liquidacion_id: "tl-edificacion",
      tipo_liquidacion_codigo: "EDIFICACION",
      tipo_liquidacion_nombre: "Edificación",
      especialidad_id: "esp-1",
      especialidad_nombre: "Estructuras",
      tipo: "TITULAR",
      periodo_inicio: "2026-01-01",
      periodo_fin: null,
      es_vigente: true,
    },
    {
      id: "op-taludes-san-isidro",
      municipalidad_id: "muni-san-isidro",
      municipalidad_nombre: "SAN ISIDRO",
      tipo_liquidacion_id: "tl-taludes",
      tipo_liquidacion_codigo: "TALUDES",
      tipo_liquidacion_nombre: "Taludes",
      especialidad_id: "esp-1",
      especialidad_nombre: "Estructuras",
      tipo: "ALTERNO",
      periodo_inicio: "2026-01-01",
      periodo_fin: null,
      es_vigente: true,
    },
    {
      id: "op-wildcard",
      municipalidad_id: "muni-miraflores",
      municipalidad_nombre: "MIRAFLORES",
      tipo_liquidacion_id: null,
      tipo_liquidacion_codigo: null,
      tipo_liquidacion_nombre: null,
      especialidad_id: "esp-1",
      especialidad_nombre: "Estructuras",
      tipo: "TITULAR",
      periodo_inicio: "2026-01-01",
      periodo_fin: null,
      es_vigente: true,
    },
  ],
}));

vi.mock("@/features/finanzas/hooks/useDelegadoOperatividades", () => ({
  useDelegadoOperatividades: () => ({
    data: {
      operatividades: OPERATIVIDADES,
      delegado_id: "delegado-1",
      nombre_completo: "GONZALO EMILIO FERNANDEZ VALDERRAMA",
      cip: "118318",
    },
    isLoading: false,
    isError: false,
  }),
}));

import { DelegadoOperacionSmartField } from "./DelegadoOperacionSmartField";

/** Radix llama a `scrollIntoView`, que jsdom no implementa. */
beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

function renderizar(selectedId?: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const Wrapper = ({ children }: { children?: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );

  return render(
    <Wrapper>
      <DelegadoOperacionSmartField
        cip="118318"
        selectedId={selectedId}
        onSelect={vi.fn()}
      />
    </Wrapper>,
  );
}

async function elegirFiltro(etiqueta: string, opcion: RegExp) {
  fireEvent.click(screen.getByLabelText(etiqueta));
  const element = await screen.findByRole("option", { name: opcion });
  fireEvent.click(element);
}

describe("DelegadoOperacionSmartField — filtro front-only", () => {
  it("sin filtro muestra todas las operatividades", () => {
    renderizar();

    expect(screen.getAllByText("MIRAFLORES").length).toBe(2);
    expect(screen.getAllByText("SAN ISIDRO").length).toBe(1);
  });

  it("el filtro por tipo deja solo las operatividades de ese tipo y el wildcard", async () => {
    renderizar();

    await elegirFiltro("Tipo de Liquidación", /Edificación/i);

    await waitFor(() => {
      expect(screen.queryAllByText("SAN ISIDRO")).toHaveLength(0);
    });
    // El wildcard sigue visible: es válido para cualquier tipo.
    expect(screen.getAllByText("Todos los tipos").length).toBeGreaterThan(0);
  });

  it("el filtro por municipalidad deja solo las de ese municipio", async () => {
    renderizar();

    await elegirFiltro("Municipalidad", /SAN ISIDRO/i);

    await waitFor(() => {
      expect(screen.queryAllByText("MIRAFLORES")).toHaveLength(0);
    });
    expect(screen.getAllByText("SAN ISIDRO").length).toBeGreaterThan(0);
  });

  it("la operatividad SELECCIONADA no desaparece al filtrar", async () => {
    renderizar("op-taludes-san-isidro");

    await elegirFiltro("Tipo de Liquidación", /Edificación/i);

    // El filtro acorta la lista, pero lo elegido sigue vigente y visible.
    await waitFor(() => {
      expect(screen.getAllByText("SAN ISIDRO").length).toBeGreaterThan(0);
    });
  });

  it("los dos filtros combinados sin coincidencias muestran su propio estado vacío", async () => {
    renderizar();

    await elegirFiltro("Tipo de Liquidación", /Edificación/i);
    await elegirFiltro("Municipalidad", /SAN ISIDRO/i);

    expect(
      screen.getByText(/Ninguna operatividad coincide/i),
    ).toBeInTheDocument();
  });
});
