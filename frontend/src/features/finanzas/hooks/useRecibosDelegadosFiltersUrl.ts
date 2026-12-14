"use client";

import { useUrlFilters } from "@/hooks/system/useUrlFilters";

/**
 * URL-driven filter state for RecibosDelegados listing.
 *
 * Thin wrapper around generic `useUrlFilters` hook.
 * Backend filters: delegado_cip (string), municipalidad_id (UUID), periodo (int),
 * mes (int), tipo_liquidacion_codigo (string, opcional).
 *
 * URL params use the same name as the backend query param
 * for direct compatibility.
 */
export function useRecibosDelegadosFiltersUrl(): {
  filtros: {
    delegado_cip?: string;
    municipalidad_id?: string;
    periodo?: number;
    mes?: number;
    tipo_liquidacion_codigo?: string;
  };
  setFiltros: (next: {
    delegado_cip?: string;
    municipalidad_id?: string;
    periodo?: number;
    mes?: number;
    tipo_liquidacion_codigo?: string;
  }) => void;
  clearFiltros: () => void;
} {
  const { filtros, setFiltros, clearFiltros } = useUrlFilters<{
    delegado_cip?: string;
    municipalidad_id?: string;
    periodo?: number;
    mes?: number;
    tipo_liquidacion_codigo?: string;
  }>({
    config: [
      { filterKey: "delegado_cip", paramKey: "delegado_cip" },
      { filterKey: "municipalidad_id", paramKey: "municipalidad_id" },
      {
        filterKey: "periodo",
        paramKey: "periodo",
        parse: (v) => parseInt(v, 10),
      },
      { filterKey: "mes", paramKey: "mes", parse: (v) => parseInt(v, 10) },
      {
        filterKey: "tipo_liquidacion_codigo",
        paramKey: "tipo_liquidacion_codigo",
      },
    ],
    numberKeys: new Set(["periodo", "mes"]),
  });

  return {
    filtros: filtros as {
      delegado_cip?: string;
      municipalidad_id?: string;
      periodo?: number;
      mes?: number;
      tipo_liquidacion_codigo?: string;
    },
    setFiltros,
    clearFiltros,
  };
}
