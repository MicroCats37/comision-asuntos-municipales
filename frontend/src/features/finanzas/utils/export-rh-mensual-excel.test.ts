import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ReciboHonorarioDelegadoMensual,
  ReciboHonorarioInspectorMensual,
} from "@/features/finanzas/schemas/recibo-honorario.schema";

const writeFile = vi.fn();
const jsonToSheet = vi.fn((rows: unknown) => rows);
const bookAppendSheet = vi.fn();
const sheetAddAoa = vi.fn();

vi.mock("xlsx", () => ({
  utils: {
    book_new: vi.fn(() => ({})),
    json_to_sheet: (rows: unknown) => jsonToSheet(rows),
    book_append_sheet: (workbook: unknown, worksheet: unknown, name: string) =>
      bookAppendSheet(workbook, worksheet, name),
    sheet_add_aoa: (worksheet: unknown, rows: unknown, options: unknown) =>
      sheetAddAoa(worksheet, rows, options),
  },
  writeFile: (workbook: unknown, fileName: string) =>
    writeFile(workbook, fileName),
}));

const {
  buildRhMensualDelegadosRows,
  buildRhMensualDelegadosTotalesRows,
  exportRhMensualDelegadosExcel,
  exportRhMensualDelegadosTotalesExcel,
  exportRhMensualInspectoresExcel,
} = await import("./export-rh-mensual-excel");

const detalleDelegado = (
  expediente: string,
  monto: number,
  numeroRh: string | null = "1",
) => ({
  liquidacion_delegado_id: `asig-${expediente}`,
  detalle_id: `det-${expediente}`,
  expediente,
  fecha_revision: "2026-01-20",
  numero_revision: 2,
  total_liquidacion: monto,
  sub_total_liquidacion: monto,
  numero_rh: numeroRh,
  imp_bruto: monto,
  renta_cip: monto * 0.25,
  aporte_codemu: monto * 0.05,
  fondo_comun: monto * 0.1,
  neto_honorario: monto * 0.6,
  periodo: 2026,
  mes: 1,
  dictamen_revision: "FAVORABLE",
  fecha_presentacion: "2026-01-15",
  liquidacion_especifica_numero: 55163,
  comprobante_activo: { tipo_comprobante: "F", serie: "001", numero: "55" },
});

const contextoOperacion = (
  id: string,
  municipalidad: string,
  tipoLiquidacion: string,
  especialidad: string,
) => ({
  id: `op-${id}`,
  municipalidad_id: `mun-${id}`,
  municipalidad_nombre: municipalidad,
  tipo_liquidacion_id: `tipo-${id}`,
  tipo_liquidacion_codigo: "EDIF",
  tipo_liquidacion_nombre: tipoLiquidacion,
  especialidad_id: `esp-${id}`,
  especialidad_nombre: especialidad,
  tipo: "TITULAR",
});

const delegatedRows = [
  {
    id: "rh-1",
    numero: 101,
    periodo: 2026,
    mes: 1,
    fecha_registro: "2026-01-31T10:00:00",
    delegado: { id: "d1", nombre_completo: "Delegado Uno", cip: "118318" },
    totales: {
      sub_total: 1500,
      renta_cip: 375,
      aporte_codemu: 75,
      fondo_comun: 150,
      neto_honorario: 900,
    },
    // El NRO RH llega desordenado: el aplanado debe ordenarlo.
    detalles: [
      detalleDelegado("113387-26", 1000, "2"),
      detalleDelegado("113388-26", 500, "1"),
    ],
    variables_calculo: {
      tasa_renta_cip: 0.25,
      tasa_aporte_codemu: 0.05,
      tasa_fondo_comun: 0.1,
    },
    delegado_operacion_context: contextoOperacion(
      "1",
      "MUNICIPALIDAD A",
      "EDIFICACION",
      "ESTRUCTURAL",
    ),
  },
  {
    id: "rh-2",
    numero: 102,
    periodo: 2026,
    mes: 1,
    fecha_registro: "2026-01-31T11:00:00",
    delegado: { id: "d2", nombre_completo: "Delegado Dos", cip: "118319" },
    totales: {
      sub_total: 800,
      renta_cip: 200,
      aporte_codemu: 40,
      fondo_comun: 80,
      neto_honorario: 480,
    },
    detalles: [detalleDelegado("113389-26", 800, "1")],
    variables_calculo: {
      tasa_renta_cip: 0.25,
      tasa_aporte_codemu: 0.05,
      tasa_fondo_comun: 0.1,
    },
    delegado_operacion_context: contextoOperacion(
      "2",
      "MUNICIPALIDAD B",
      "INSPECCION",
      "RESIDENTE",
    ),
  },
  {
    // RH legacy sin operatividad y sin liquidaciones: no aporta nada.
    id: "rh-3",
    numero: 103,
    periodo: 2026,
    mes: 1,
    fecha_registro: "2026-01-31T12:00:00",
    delegado: { id: "d3", nombre_completo: "Delegado Tres", cip: "118320" },
    totales: {
      sub_total: 0,
      renta_cip: 0,
      aporte_codemu: 0,
      fondo_comun: 0,
      neto_honorario: 0,
    },
    detalles: [],
    variables_calculo: {
      tasa_renta_cip: 0.25,
      tasa_aporte_codemu: 0.05,
      tasa_fondo_comun: 0.1,
    },
    delegated_operacion_context: null,
  },
] as unknown as ReciboHonorarioDelegadoMensual[];

const inspectorRows = [
  {
    id: "rh-i1",
    numero: 201,
    periodo: 2026,
    mes: 1,
    fecha_registro: "2026-01-31T10:00:00",
    inspector: {
      id: "i1",
      nombre_completo: "Inspector Uno",
      cip: "CIP-88888",
    },
    totales: {
      inspecciones_programadas: 5,
      inspecciones_liquidadas: 3,
      inspecciones_pagadas_hasta_mes_anterior: 0,
      saldo_restante: 2,
      sub_total: 1500,
      descuento: 225,
      honorarios: 1275,
      tasa_descuento_aplicada: 0.15,
    },
    detalles: [
      {
        detalle_id: "det-i1",
        expediente: "113387-26",
        nombre_propietario: "Propietario Uno",
        distrito: "LIMA",
        importe_bruto: 1500,
        inspecciones_programadas: 5,
        inspecciones_liquidadas: 3,
        inspecciones_pagadas_hasta_mes_anterior: 0,
        costo_por_inspeccion: 500,
        monto_contribuido: 1500,
        saldo_restante: 2,
        liquidacion_especifica_numero: 55163,
        numero_revision: 3,
        comprobante_activo: null,
        honorarios: 1275,
        descuento: 225,
        sub_total: 1500,
        fecha_revision: "2026-01-20",
        fecha_presentacion: "2026-01-15",
        dictamen_revision: "CONFORME",
      },
    ],
    variables_calculo: {
      escala_id: "esc1",
      escala_nombre: "Escala 15%",
      rango_aplicado: {
        monto_minimo: 0,
        monto_maximo: null,
        porcentaje_descuento: 15,
      },
    },
  },
] as unknown as ReciboHonorarioInspectorMensual[];

describe("export-rh-mensual-excel", () => {
  beforeEach(() => {
    writeFile.mockClear();
    jsonToSheet.mockClear();
    bookAppendSheet.mockClear();
    sheetAddAoa.mockClear();
  });

  it("aplana una fila por liquidación de Delegado (no por recibo)", () => {
    const filas = buildRhMensualDelegadosRows(delegatedRows);

    // 3 liquidaciones en total; el RH-3 no tiene liquidaciones.
    expect(filas).toHaveLength(3);

    const primera = filas[0];
    expect(primera["NRO RH"]).toBe("1");
    expect(primera["N° RH Recibo"]).toBeUndefined();
    expect(primera.Delegado).toBe("Delegado Uno");
    expect(primera.CIP).toBe("118318");
    expect(primera.Expediente).toBe("113388-26");
    expect(primera["Nro Liq."]).toBe(55163);
    expect(primera.Dictamen).toBe("FAVORABLE");
    expect(primera["Importe bruto"]).toBe(500);
    expect(primera["Neto honorario"]).toBe(300);
  });

  it("ordena los detalles por NRO RH ascendente", () => {
    const filas = buildRhMensualDelegadosRows(delegatedRows);

    expect(filas.map((fila) => fila["NRO RH"])).toEqual(["1", "2", "1"]);
    // Dentro del RH-1 el detalle con NRO RH "1" va primero.
    expect(filas[0].Expediente).toBe("113388-26");
    expect(filas[1].Expediente).toBe("113387-26");
  });

  it("incluye NRO RH, Municipalidad, Tipo de liquidación y Especialidad", () => {
    const filas = buildRhMensualDelegadosRows(delegatedRows);

    expect(filas[0]["NRO RH"]).toBe("1");
    expect(filas[0].Municipalidad).toBe("MUNICIPALIDAD A");
    expect(filas[0]["Tipo de liquidación"]).toBe("EDIFICACION");
    expect(filas[0].Especialidad).toBe("ESTRUCTURAL");
    expect(filas[2].Municipalidad).toBe("MUNICIPALIDAD B");
    expect(filas[2]["Tipo de liquidación"]).toBe("INSPECCION");
    expect(filas[2].Especialidad).toBe("RESIDENTE");
  });

  it("exporta el detalle de Delegado con fila de TOTALES", () => {
    exportRhMensualDelegadosExcel(delegatedRows, { periodo: 2026, mes: 1 });

    const sheet = jsonToSheet.mock.calls[0]?.[0] as Array<
      Record<string, string | number>
    >;

    // 3 liquidaciones + 1 fila de totales.
    expect(sheet).toHaveLength(4);

    const totales = sheet[sheet.length - 1];
    expect(totales.Delegado).toBe("TOTALES");
    expect(totales.Periodo).toBe("2026-01");
    expect(totales["Importe bruto"]).toBe(2300);
    expect(totales["Renta CIP"]).toBe(575);
    expect(totales["Neto honorario"]).toBe(1380);

    expect(writeFile).toHaveBeenCalledWith(
      expect.anything(),
      "rh-mensual-delegados-2026-01.xlsx",
    );
  });

  it("exporta los totales por ingeniero-municipalidad con TOTAL GENERAL", () => {
    const filas = buildRhMensualDelegadosTotalesRows(delegatedRows);

    // 2 grupos (uno por ingeniero-municipalidad) + 1 TOTAL GENERAL.
    expect(filas).toHaveLength(3);

    expect(filas[0].CIP).toBe("118318");
    expect(filas[0].Delegado).toBe("Delegado Uno");
    expect(filas[0].Municipalidad).toBe("MUNICIPALIDAD A");
    expect(filas[0]["Tipo de liquidación"]).toBe("EDIFICACION");
    expect(filas[0].Especialidad).toBe("ESTRUCTURAL");
    expect(filas[0]["N° RH"]).toBeUndefined();
    expect(filas[0]["N° Liquidaciones"]).toBe(2);
    expect(filas[0]["Importe bruto"]).toBe(1500);
    expect(filas[0]["Neto honorario"]).toBe(900);

    expect(filas[1].CIP).toBe("118319");
    expect(filas[1].Municipalidad).toBe("MUNICIPALIDAD B");
    expect(filas[1]["N° Liquidaciones"]).toBe(1);
    expect(filas[1]["Importe bruto"]).toBe(800);

    const general = filas[filas.length - 1];
    expect(general.Delegado).toBe("TOTAL GENERAL");
    expect(general["N° RH"]).toBeUndefined();
    expect(general["N° Liquidaciones"]).toBe(3);
    expect(general["Importe bruto"]).toBe(2300);
    expect(general["Renta CIP"]).toBe(575);
    expect(general["Neto honorario"]).toBe(1380);
  });

  it("descarga el Excel de totales en un archivo aparte", () => {
    exportRhMensualDelegadosTotalesExcel(delegatedRows, {
      periodo: 2026,
      mes: 1,
    });

    expect(bookAppendSheet).toHaveBeenCalledWith(
      expect.anything(),
      expect.anything(),
      "Totales Delegado Municipalidad",
    );
    expect(sheetAddAoa).toHaveBeenCalledWith(
      expect.anything(),
      expect.arrayContaining([
        ["Especialidad", "Total Fondo común"],
        ["ESTRUCTURAL", 150],
        ["TOTAL GENERAL", 230],
      ]),
      { origin: -1 },
    );
    expect(writeFile).toHaveBeenCalledWith(
      expect.anything(),
      "rh-mensual-delegados-totales-2026-01.xlsx",
    );
  });

  it("exporta el detalle de Inspectores con fila de TOTALES", () => {
    exportRhMensualInspectoresExcel(inspectorRows, { periodo: 2026, mes: 1 });

    const sheet = jsonToSheet.mock.calls[0]?.[0] as Array<
      Record<string, string | number>
    >;

    // 1 liquidación + 1 fila de totales.
    expect(sheet).toHaveLength(2);

    const primera = sheet[0];
    expect(primera["N° RH"]).toBe(201);
    expect(primera.Inspector).toBe("Inspector Uno");
    expect(primera.CIP).toBe("CIP-88888");
    expect(primera.Expediente).toBe("113387-26");
    expect(primera.Propietario).toBe("Propietario Uno");
    expect(primera.Honorarios).toBe(1275);

    const totales = sheet[sheet.length - 1];
    expect(totales.Inspector).toBe("TOTALES");
    expect(totales.Honorarios).toBe(1275);
    expect(totales["IO incluidas" as string]).toBeUndefined();

    expect(writeFile).toHaveBeenCalledWith(
      expect.anything(),
      "rh-mensual-inspectores-2026-01.xlsx",
    );
  });
});
