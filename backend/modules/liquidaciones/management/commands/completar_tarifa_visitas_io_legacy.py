"""Completa la tarifa (y el % UIT) de las liquidaciones IO legacy en modo MANUAL.

Por que
------
El importador legacy de IO deja la liquidacion en modo MANUAL cuando la TASA
de la fila no coincide con ninguna tarifa del catalogo, y en ese caso no
persiste ni el ``porcentaje_uit`` ni la ``tarifa_aplicada`` (patron nullable de
PO/M2, decision registrada en Engram #7985). El importe queda correcto (se
recalculo con el UIT de la epoca), pero el admin muestra "% UIT 0,00%" y
"COSTO / VISITA S/ 0,00".

La logica que cierra el hueco
---------------------------
El **% UIT pertenece a la CATEGORIA** (cat 1 = 3,2 %, cat 2 = 3,7 %,
cat 3 = 4,2 %, cat 4 = 8,8 %) y **no a la epoca**: lo que cambia con la
epoca es el UIT (y por eso el importe). Asi que, si la liquidacion tiene
categoria y el % que implica su propio importe coincide EXACTAMENTE con el de
la tarifa de esa categoria, se le asigna esa tarifa: no se inventa ningun
valor, se completa el desglose que faltaba.

Reglas
------
* No se cambia el importe, ni el modo de calculo, ni el UIT, ni los vinculos.
* Solo se completa cuando el % implicito coincide con el de la tarifa.
* Dry-run por defecto; ``--apply`` es obligatorio para escribir.
* ``--csv-output`` es obligatorio: una fila por liquidacion revisada.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.liquidacion_tipo import (
    LiquidacionPorCategoriaVisitas,
)
from modules.liquidaciones.domain.models.liquidacion.liquidacion_tipo.tarifas_reglas import (
    TarifaPorCategoriaVisitas,
)
from modules.liquidaciones.management.commands.import_legacy_inspeccion_obra import (
    _uit_vigente_en_fecha,
)

TOLERANCIA = Decimal("0.000001")

STATUS_ASIGNAR = "ASIGNAR_TARIFA"
STATUS_INFERIR = "INFERIR_TARIFA"
STATUS_SIN_CATEGORIA = "SIN_CATEGORIA_UTIL"
STATUS_PCT_DISTINTO = "PCT_IMPLICITO_NO_COINCIDE"
STATUS_SIN_DATOS = "SIN_DATOS_PARA_DERIVAR"


class Command(BaseCommand):
    help = (
        "Completa porcentaje_uit y tarifa_aplicada de las liquidaciones IO "
        "legacy en modo MANUAL usando la categoria de la tarifa vigente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--csv-output", required=True)

    def handle(self, *args, **options):
        catalogo = defaultdict(list)
        for t in TarifaPorCategoriaVisitas.objects.all():
            catalogo[str(t.categoria_visitas).strip()].append(t)

        filas = []
        candidatos = LiquidacionPorCategoriaVisitas.objects.filter(
            liquidacion_general__tipo_liquidacion__codigo="INSPECCION_OBRA",
            liquidacion_general__modo_calculo="MANUAL",
            porcentaje_uit__isnull=True,
        ).select_related("liquidacion_general__inspeccion_obra")

        for lcv in candidatos.select_related("liquidacion_general").iterator(
            chunk_size=2000
        ):
            lg = lcv.liquidacion_general
            insp = getattr(lg, "inspeccion_obra", None)
            numero = insp.numero if insp else ""
            cat = lcv.categoria
            cat_key = str(cat).strip() if cat else ""
            # el legacy escribe la categoria como numero ("4") o con prefijo ("C4")
            if cat_key and cat_key[0].upper() == "C" and cat_key[1:].isdigit():
                cat_key = cat_key[1:]
            tarifa = catalogo.get(cat_key, [None])[0] if cat_key else None
            status = ""
            pct_implicito = None
            detalle = ""

            if not tarifa:
                status = STATUS_SIN_CATEGORIA
                detalle = (
                    f"categoria={cat!r} no corresponde a una tarifa del catalogo "
                    f"(disponibles: {sorted(catalogo)})"
                )
            else:
                uit_epoca = _uit_vigente_en_fecha(lg.fecha_registro)
                if not uit_epoca or not lcv.cantidad_visitas or not lg.sub_total:
                    status = STATUS_SIN_DATOS
                    detalle = (
                        f"faltan datos para derivar el %: uit_epoca={uit_epoca}, "
                        f"visitas={lcv.cantidad_visitas}, sub_total={lg.sub_total}"
                    )
                else:
                    pct_implicito = (
                        Decimal(lg.sub_total)
                        / (Decimal(lcv.cantidad_visitas) * Decimal(uit_epoca))
                    ).quantize(Decimal("0.000001"))
                    if abs(pct_implicito - Decimal(tarifa.porcentaje_uit)) > TOLERANCIA:
                        status = STATUS_PCT_DISTINTO
                        detalle = (
                            f"el importe implica {pct_implicito} (UIT de epoca "
                            f"{uit_epoca}) y la tarifa de la categoria {cat} es "
                            f"{tarifa.porcentaje_uit}: la tasa que aplico el legacy "
                            "no es una tarifa del catalogo"
                        )
                    else:
                        status = STATUS_ASIGNAR
                        detalle = (
                            f"categoria {cat} -> tarifa {tarifa.porcentaje_uit} "
                            f"({tarifa.porcentaje_uit * 100:.2f} % del UIT de su epoca "
                            f"{uit_epoca})"
                        )
                        if options["apply"]:
                            lcv.porcentaje_uit = tarifa.porcentaje_uit
                            lcv.tarifa_aplicada = tarifa
                            lcv.save(update_fields=["porcentaje_uit", "tarifa_aplicada", "updated_at"])

            filas.append(
                {
                    "id_legacy": numero,
                    "expediente": lg.expediente,
                    "categoria": cat or "",
                    "pct_implicito_del_importe": pct_implicito or "",
                    "pct_de_la_tarifa": tarifa.porcentaje_uit if tarifa else "",
                    "estado": status,
                    "detalle": detalle,
                    "modo_calculo": lg.modo_calculo,
                    "sub_total": lg.sub_total,
                    "total": lg.total,
                    "uit_snapshot": lg.uit_snapshot,
                    "fecha_registro": lg.fecha_registro,
                }
            )

        salida = options["csv_output"]
        with open(salida, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(filas[0].keys()))
            writer.writeheader()
            writer.writerows(filas)

        conteo = Counter(f["estado"] for f in filas)
        modo = "APPLY" if options["apply"] else "DRY-RUN"
        self.stdout.write(f"=== Tarifa % visita de liquidaciones IO legacy en MANUAL ({modo}) ===")
        for k, v in conteo.most_common():
            self.stdout.write(f"  {v:>6}  {k}")
        self.stdout.write(f"  total revisadas: {len(filas)}")
        self.stdout.write(f"  CSV: {salida}")
        if options["apply"]:
            self.stdout.write(
                f"  escritas: {conteo.get(STATUS_ASIGNAR, 0)} liquidaciones con "
                "porcentaje_uit y tarifa_aplicada"
            )
