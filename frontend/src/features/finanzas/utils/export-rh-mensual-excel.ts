/**
 * Exportación a Excel del listado de RH MENSUAL (Delegados e Inspectores).
 *
 * Una fila por LIQUIDACIÓN (detalle del RH), no por recibo: se aplana el
 * `detalles[]` que el listado ya devuelve anidado en cada RH. El Excel lleva
 * el contexto del recibo (N° RH, persona, periodo) + el detalle de la
 * liquidación (expediente, fechas, dictamen, importes) y cierra con una fila
 * de TOTALES.
 *
 * Se genera en el frontend: la API devuelve el conjunto COMPLETO filtrado
 * (sin_paginacion=true) y aquí se aplana.
 */
import * as XLSX from "xlsx";
import type {
  ReciboHonorarioDelegadoMensual,
  ReciboHonorarioInspectorMensual,
} from "@/features/finanzas/schemas/recibo-honorario.schema";
import { safeFilePart } from "./export-rh-detalle-excel";
import { ordenarPorNumeroRh } from "./rh-numero-rh";

type ExcelRow = Record<string, string | number>;

export interface RhMensualExcelPeriodo {
  periodo: number;
  mes: number;
}

function periodoLabel(periodo: number, mes: number): string {
  return `${periodo}-${String(mes).padStart(2, "0")}`;
}

function descargarLibro(
  rows: ExcelRow[],
  sheetName: string,
  fileName: string,
): void {
  const workbook = XLSX.utils.book_new();
  const worksheet = XLSX.utils.json_to_sheet(rows);
  XLSX.utils.book_append_sheet(workbook, worksheet, sheetName);
  XLSX.writeFile(workbook, fileName);
}

function descargarLibroConResumenEspecialidad(
  rows: ExcelRow[],
  resumenEspecialidad: ExcelRow[],
  sheetName: string,
  fileName: string,
): void {
  const workbook = XLSX.utils.book_new();
  const worksheet = XLSX.utils.json_to_sheet(rows);
  XLSX.utils.sheet_add_aoa(
    worksheet,
    [
      [],
      ["Especialidad", "Total Fondo común"],
      ...resumenEspecialidad.map((fila) => [
        fila.Especialidad,
        fila["Total Fondo común"],
      ]),
    ],
    { origin: -1 },
  );
  XLSX.utils.book_append_sheet(workbook, worksheet, sheetName);
  XLSX.writeFile(workbook, fileName);
}

const suma = (filas: ExcelRow[], clave: string) =>
  filas.reduce((acc, fila) => acc + (Number(fila[clave]) || 0), 0);

/** Columnas de importe del detalle de Delegado (hoja 1). */
const COLUMNAS_IMPORTE_DELEGADOS = [
  "Total liquidacion",
  "Sub total liquidacion",
  "Importe bruto",
  "Renta CIP",
  "Aporte CODEMU",
  "Fondo común",
  "Neto honorario",
] as const;

/**
 * Aplana los RH de Delegado en una fila por liquidación.
 *
 * El detalle lleva el CONTEXTO completo de la operatividad (municipalidad,
 * tipo de liquidación y especialidad) y el `numero_rh` de la fila. Los
 * detalles de cada RH se ordenan con el ordenador canónico por `numero_rh`
 * (mismo que la card), de modo que el archivo y la pantalla no diverjan.
 */
export function buildRhMensualDelegadosRows(
  rows: ReciboHonorarioDelegadoMensual[],
): ExcelRow[] {
  const salida: ExcelRow[] = [];

  for (const rh of rows) {
    const persona = rh.delegado?.nombre_completo ?? "";
    const cip = rh.delegado?.cip ?? "";
    const contexto = rh.delegado_operacion_context;
    const municipalidad = contexto?.municipalidad_nombre ?? "";
    const tipoLiquidacion = contexto?.tipo_liquidacion_nombre ?? "";
    const especialidad = contexto?.especialidad_nombre ?? "";

    const detalles = ordenarPorNumeroRh(
      rh.detalles ?? [],
      (detalle) => detalle.numero_rh,
      (detalle) => detalle.liquidacion_especifica_numero,
    );

    for (const det of detalles) {
      salida.push({
        "NRO RH": det.numero_rh ?? "",
        Delegado: persona,
        CIP: cip,
        Municipalidad: municipalidad,
        "Tipo de liquidación": tipoLiquidacion,
        Especialidad: especialidad,
        Periodo: rh.periodo ?? "",
        Mes: rh.mes ?? "",
        "Nro Liq.": det.liquidacion_especifica_numero ?? "",
        Expediente: det.expediente ?? "",
        "Nro revision": det.numero_revision ?? "",
        "Nro Comp.": det.comprobante_activo
          ? `${det.comprobante_activo.serie ?? ""}-${det.comprobante_activo.numero ?? ""}`
          : "",
        "Fecha revision": det.fecha_revision ?? "",
        Dictamen: det.dictamen_revision ?? "",
        "Fecha presentacion": det.fecha_presentacion ?? "",
        "Total liquidacion": det.total_liquidacion ?? 0,
        "Sub total liquidacion": det.sub_total_liquidacion ?? 0,
        "Importe bruto": det.imp_bruto ?? 0,
        "Renta CIP": det.renta_cip ?? 0,
        "Aporte CODEMU": det.aporte_codemu ?? 0,
        "Fondo común": det.fondo_comun ?? 0,
        "Neto honorario": det.neto_honorario ?? 0,
      });
    }
  }

  return salida;
}

/** Acumulador interno de un grupo (CIP, Municipalidad) de la hoja de totales. */
interface GrupoTotales {
  cip: string;
  delegado: string;
  municipalidad: string;
  tipoLiquidacion: string;
  especialidad: string;
  liquidaciones: number;
  totalLiquidacion: number;
  subTotalLiquidacion: number;
  impBruto: number;
  rentaCip: number;
  aporteCodemu: number;
  fondoComun: number;
  netoHonorario: number;
}

/**
 * Totales por INGENIERO-MUNICIPALIDAD-TIPO-ESPECIALIDAD: una fila por cada
 * combinación y una fila final de TOTAL GENERAL.
 *
 * La municipalidad es la de la operatividad del RH (`delegado_operacion_context`).
 * Los RH legacy sin operatividad se agrupan con municipalidad vacía (celda
 * vacía, nunca 0) para no perder sus importes.
 */
export function buildRhMensualDelegadosTotalesRows(
  rows: ReciboHonorarioDelegadoMensual[],
): ExcelRow[] {
  const grupos = new Map<string, GrupoTotales>();

  for (const rh of rows) {
    const detalles = rh.detalles ?? [];
    // Un RH sin liquidaciones no aporta nada que totalizar: no crea grupo.
    if (detalles.length === 0) continue;

    const cip = rh.delegado?.cip ?? "";
    const municipalidad =
      rh.delegado_operacion_context?.municipalidad_nombre ?? "";
    const tipoLiquidacion =
      rh.delegado_operacion_context?.tipo_liquidacion_nombre ?? "";
    const especialidad =
      rh.delegado_operacion_context?.especialidad_nombre ?? "";
    const clave = `${cip}|${municipalidad}|${tipoLiquidacion}|${especialidad}`;

    let grupo = grupos.get(clave);
    if (!grupo) {
      grupo = {
        cip,
        delegado: rh.delegado?.nombre_completo ?? "",
        municipalidad,
        tipoLiquidacion,
        especialidad,
        liquidaciones: 0,
        totalLiquidacion: 0,
        subTotalLiquidacion: 0,
        impBruto: 0,
        rentaCip: 0,
        aporteCodemu: 0,
        fondoComun: 0,
        netoHonorario: 0,
      };
      grupos.set(clave, grupo);
    }

    for (const det of detalles) {
      grupo.liquidaciones += 1;
      grupo.totalLiquidacion += det.total_liquidacion ?? 0;
      grupo.subTotalLiquidacion += det.sub_total_liquidacion ?? 0;
      grupo.impBruto += det.imp_bruto ?? 0;
      grupo.rentaCip += det.renta_cip ?? 0;
      grupo.aporteCodemu += det.aporte_codemu ?? 0;
      grupo.fondoComun += det.fondo_comun ?? 0;
      grupo.netoHonorario += det.neto_honorario ?? 0;
    }
  }

  const ordenados = [...grupos.values()].sort((a, b) => {
    if (a.cip !== b.cip) return a.cip.localeCompare(b.cip);
    if (a.delegado !== b.delegado) return a.delegado.localeCompare(b.delegado);
    if (a.municipalidad !== b.municipalidad) {
      return a.municipalidad.localeCompare(b.municipalidad);
    }
    if (a.tipoLiquidacion !== b.tipoLiquidacion) {
      return a.tipoLiquidacion.localeCompare(b.tipoLiquidacion);
    }
    return a.especialidad.localeCompare(b.especialidad);
  });

  const salida: ExcelRow[] = ordenados.map((grupo) => ({
    CIP: grupo.cip,
    Delegado: grupo.delegado,
    Municipalidad: grupo.municipalidad,
    "Tipo de liquidación": grupo.tipoLiquidacion,
    Especialidad: grupo.especialidad,
    "N° Liquidaciones": grupo.liquidaciones,
    "Total liquidacion": grupo.totalLiquidacion,
    "Sub total liquidacion": grupo.subTotalLiquidacion,
    "Importe bruto": grupo.impBruto,
    "Renta CIP": grupo.rentaCip,
    "Aporte CODEMU": grupo.aporteCodemu,
    "Fondo común": grupo.fondoComun,
    "Neto honorario": grupo.netoHonorario,
  }));

  const general: ExcelRow = {
    CIP: "",
    Delegado: "TOTAL GENERAL",
    Municipalidad: "",
    "Tipo de liquidación": "",
    Especialidad: "",
    "N° Liquidaciones": ordenados.reduce(
      (acc, grupo) => acc + grupo.liquidaciones,
      0,
    ),
  };
  for (const clave of COLUMNAS_IMPORTE_DELEGADOS) {
    general[clave] = suma(salida, clave);
  }

  return [...salida, general];
}

function buildFondoComunPorEspecialidad(rows: ExcelRow[]): ExcelRow[] {
  const fondosPorEspecialidad = new Map<string, number>();

  for (const fila of rows) {
    if (fila.Delegado === "TOTAL GENERAL") continue;
    const especialidad = String(fila.Especialidad ?? "");
    fondosPorEspecialidad.set(
      especialidad,
      (fondosPorEspecialidad.get(especialidad) ?? 0) +
        (Number(fila["Fondo común"]) || 0),
    );
  }

  const resumen = [...fondosPorEspecialidad.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([especialidad, fondoComun]) => ({
      Especialidad: especialidad,
      "Total Fondo común": fondoComun,
    }));

  resumen.push({
    Especialidad: "TOTAL GENERAL",
    "Total Fondo común": suma(resumen, "Total Fondo común"),
  });
  return resumen;
}

/**
 * Aplana los RH de Inspector en una fila por IO (liquidación).
 */
export function buildRhMensualInspectoresRows(
  rows: ReciboHonorarioInspectorMensual[],
): ExcelRow[] {
  const salida: ExcelRow[] = [];
  let item = 0;

  for (const rh of rows) {
    const persona = rh.inspector?.nombre_completo ?? "";
    const cip = rh.inspector?.cip ?? "";

    for (const det of rh.detalles ?? []) {
      item += 1;
      salida.push({
        Item: item,
        "N° RH": rh.numero ?? "",
        Inspector: persona,
        CIP: cip,
        Periodo: rh.periodo ?? "",
        Mes: rh.mes ?? "",
        "Nro Liq.": det.liquidacion_especifica_numero ?? "",
        Expediente: det.expediente ?? "",
        Propietario: det.nombre_propietario ?? "",
        Distrito: det.distrito ?? "",
        "Nro revision": det.numero_revision ?? "",
        "Nro Comp.": det.comprobante_activo
          ? `${det.comprobante_activo.serie ?? ""}-${det.comprobante_activo.numero ?? ""}`
          : "",
        "Fecha revision": det.fecha_revision ?? "",
        Dictamen: det.dictamen_revision ?? "",
        "Fecha presentacion": det.fecha_presentacion ?? "",
        "Insp. programadas": det.inspecciones_programadas ?? 0,
        "Insp. liquidadas": det.inspecciones_liquidadas ?? 0,
        "Costo/Unidad": det.costo_por_inspeccion ?? 0,
        "Monto Contribuido": det.monto_contribuido ?? 0,
        "Saldo restante": det.saldo_restante ?? 0,
        "Sub Total": det.sub_total ?? 0,
        Descuento: det.descuento ?? 0,
        Honorarios: det.honorarios ?? 0,
      });
    }
  }

  return salida;
}

/**
 * Exporta el detalle de liquidaciones de los RH de Delegado.
 */
export function exportRhMensualDelegadosExcel(
  rows: ReciboHonorarioDelegadoMensual[],
  periodo: RhMensualExcelPeriodo,
): void {
  const detalle = buildRhMensualDelegadosRows(rows);

  const totales: ExcelRow = {
    "NRO RH": "",
    Delegado: "TOTALES",
    CIP: "",
    Municipalidad: "",
    "Tipo de liquidación": "",
    Especialidad: "",
    Periodo: periodoLabel(periodo.periodo, periodo.mes),
    Mes: periodo.mes,
    "Nro Liq.": "",
    Expediente: "",
    "Nro revision": "",
    "Nro Comp.": "",
    "Fecha revision": "",
    Dictamen: "",
    "Fecha presentacion": "",
  };
  for (const clave of COLUMNAS_IMPORTE_DELEGADOS) {
    totales[clave] = suma(detalle, clave);
  }

  descargarLibro(
    [...detalle, totales],
    "RH Mensual Delegados",
    `rh-mensual-delegados-${periodoLabel(periodo.periodo, periodo.mes)}.xlsx`,
  );
}

/**
 * Exporta los TOTALES por ingeniero-municipalidad de los RH de Delegado.
 *
 * Es una SEGUNDA descarga: un archivo aparte con una fila por combinación de
 * ingeniero, municipalidad, tipo y especialidad; al final agrega el resumen de
 * Fondo común por especialidad.
 */
export function exportRhMensualDelegadosTotalesExcel(
  rows: ReciboHonorarioDelegadoMensual[],
  periodo: RhMensualExcelPeriodo,
): void {
  const totales = buildRhMensualDelegadosTotalesRows(rows);
  const resumenEspecialidad = buildFondoComunPorEspecialidad(totales);

  descargarLibroConResumenEspecialidad(
    totales,
    resumenEspecialidad,
    "Totales Delegado Municipalidad",
    `rh-mensual-delegados-totales-${periodoLabel(periodo.periodo, periodo.mes)}.xlsx`,
  );
}

/**
 * Exporta el detalle de liquidaciones de los RH de Inspectores.
 */
export function exportRhMensualInspectoresExcel(
  rows: ReciboHonorarioInspectorMensual[],
  periodo: RhMensualExcelPeriodo,
): void {
  const detalle = buildRhMensualInspectoresRows(rows);

  const totales: ExcelRow = {
    Item: "",
    "N° RH": "",
    Inspector: "TOTALES",
    CIP: "",
    Periodo: periodoLabel(periodo.periodo, periodo.mes),
    Mes: periodo.mes,
    "Nro Liq.": "",
    Expediente: "",
    Propietario: "",
    Distrito: "",
    "Nro revision": "",
    "Nro Comp.": "",
    "Fecha revision": "",
    Dictamen: "",
    "Fecha presentacion": "",
  };
  for (const clave of [
    "Insp. programadas",
    "Insp. liquidadas",
    "Costo/Unidad",
    "Monto Contribuido",
    "Saldo restante",
    "Sub Total",
    "Descuento",
    "Honorarios",
  ]) {
    totales[clave] = suma(detalle, clave);
  }

  descargarLibro(
    [...detalle, totales],
    "RH Mensual Inspectores",
    `rh-mensual-inspectores-${periodoLabel(periodo.periodo, periodo.mes)}.xlsx`,
  );
}

/** Reexporta el helper de sanitización para los nombres de archivo. */
export { safeFilePart };
