"use client";

/**
 * CalculoEstadoCandidataIcon — icono ADVISORY del estado del cálculo de una
 * candidata del RH Mensual Delegado.
 *
 * REGLAS:
 * - Es puramente INFORMATIVO: nunca deshabilita el checkbox de la fila ni
 *   bloquea la creación del RH. La decisión es del usuario.
 * - El backend sólo emite CÓDIGOS de máquina (`estado`, `motivo`); las
 *   etiquetas humanas viven AQUÍ, en el frontend.
 * - Es read-only: no dispara ninguna mutación.
 */
import {
  AlertTriangle,
  CheckCircle2,
  CircleHelp,
  type LucideIcon,
} from "lucide-react";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import type {
  CalculoCandidata,
  CalculoEstado,
} from "@/features/finanzas/schemas/rh-delegado-mensual.schema";

interface CalculoEstadoCandidataIconProps {
  calculo: CalculoCandidata;
}

/** Presentación por estado: icono, color y título. */
const ESTADO_UI: Record<
  CalculoEstado,
  { icono: LucideIcon; clases: string; etiqueta: string }
> = {
  NORMAL: {
    icono: CheckCircle2,
    clases: "text-emerald-600 dark:text-emerald-500",
    etiqueta: "Cálculo verificado",
  },
  NO_VERIFICABLE: {
    icono: CircleHelp,
    clases: "text-muted-foreground",
    etiqueta: "Cálculo no verificable",
  },
  INCONSISTENTE: {
    icono: AlertTriangle,
    clases: "text-amber-600 dark:text-amber-500",
    etiqueta: "Cálculo inconsistente",
  },
};

/** Etiquetas humanas de cada código de motivo. */
const MOTIVO_ETIQUETA: Record<string, string> = {
  OK: "Los datos persistidos son coherentes entre sí.",
  MODO_MANUAL: "El monto se ingresó manualmente (sin tarifa que verificar).",
  TOTAL_EXPLICITO:
    "El total fue ingresado de forma explícita y es el dato autoritativo.",
  TOTAL_EXPLICITO_SELECCIONADAS:
    "El total fue ingresado de forma explícita (seleccionadas) y es el dato autoritativo.",
  MOTOR_NO_SOPORTADO:
    "El motor de cálculo de esta liquidación no admite verificación automática.",
  SIN_DATOS: "Faltan datos persistidos para verificar el cálculo.",
  SIN_TARIFA:
    "No hay porcentaje de tarifa aplicado registrado para verificar el importe.",
  SIN_DETALLE_ESPECIALIDAD:
    "La liquidación no tiene detalle para la especialidad de esta candidata.",
  DIFERENCIA_SUBTOTAL_PADRE:
    "El subtotal no coincide con valor declarado × porcentaje de liquidación.",
  DIFERENCIA_ACUMULACION:
    "La diferencia entre el subtotal del padre y la suma de sus detalles no está respaldada.",
  DIFERENCIA_DETALLE:
    "El detalle de la especialidad no cuadra con su importe parcial.",
  DIFERENCIA_ATRIBUCION_ESPECIALIDAD:
    "El importe de la especialidad no corresponde al porcentaje que le corresponde del subtotal.",
  DIFERENCIA_SUBTOTAL:
    "El subtotal no coincide con el total y el IGV aplicados.",
  DIFERENCIA_TOTAL:
    "El total no coincide con el subtotal y el IGV aplicados (PO) ni con área × costo por m² (M2).",
};

const MOTIVO_DESCONOCIDO =
  "El backend reportó un motivo de verificación no reconocido.";

function formatMonto(valor: number | null | undefined): string {
  if (valor === null || valor === undefined) return "—";
  return `S/ ${valor.toFixed(2)}`;
}

export function CalculoEstadoCandidataIcon({
  calculo,
}: CalculoEstadoCandidataIconProps) {
  const ui = ESTADO_UI[calculo.estado] ?? ESTADO_UI.NO_VERIFICABLE;
  const Icono = ui.icono;
  const motivo = MOTIVO_ETIQUETA[calculo.motivo] ?? MOTIVO_DESCONOCIDO;

  return (
    <TooltipProvider delayDuration={0}>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            aria-label={`${ui.etiqueta}. ${motivo}`}
            title={ui.etiqueta}
            className={`inline-flex h-7 w-7 shrink-0 cursor-help items-center justify-center rounded border border-transparent ${ui.clases}`}
          >
            <Icono className="h-4 w-4" aria-hidden="true" />
          </button>
        </TooltipTrigger>
        <TooltipContent
          side="top"
          sideOffset={4}
          className="max-w-xs flex-col items-start gap-1"
        >
          <p className="font-semibold">{ui.etiqueta}</p>
          <p>{motivo}</p>
          {calculo.estrategia_cotizacion ? (
            <p className="text-[11px] opacity-80">
              Estrategia de cotización: {calculo.estrategia_cotizacion}
            </p>
          ) : null}
          {calculo.diferencias.length > 0 ? (
            <ul className="mt-0.5 space-y-0.5 text-[11px] opacity-90">
              {calculo.diferencias.map((diferencia) => (
                <li key={diferencia.campo}>
                  {diferencia.campo}: esperado{" "}
                  {formatMonto(diferencia.esperado)} · registrado{" "}
                  {formatMonto(diferencia.registrado)} · diferencia{" "}
                  {formatMonto(diferencia.diferencia)}
                </li>
              ))}
            </ul>
          ) : null}
          <p className="text-[11px] opacity-70">
            Aviso informativo: no impide seleccionar la candidata ni crear el
            RH.
          </p>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
