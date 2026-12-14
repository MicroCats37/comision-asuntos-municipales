"""Audit and remove duplicate inspector assignments from IO liquidations.

The command runs in two explicit phases. ``rh`` removes links proven to come
from the December 2026 RH import. ``remaining`` resolves the legacy collisions
left afterwards. Every run writes a closed CSV manifest before any mutation.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count

from modules.finanzas.domain.models.detalle_honorario_inspector import (
    DetalleHonorarioInspector,
)
from modules.liquidaciones.domain.models.inspector import LiquidacionInspector
from modules.liquidaciones.domain.models.liquidacion.liquidacion_especifico.liquidacion_inspeccion_obra import (
    LiquidacionInspeccionObra,
)
from modules.liquidaciones.management.commands.import_legacy_inspeccion_obra import (
    DEFAULT_DATA_PATH,
    _normalize_legacy_cip,
    _parse_row,
    _read_tsv,
)


PROJECT_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_RH_EQUIVALENCE = (
    PROJECT_ROOT
    / "result"
    / "IO"
    / "legacy_rh_inspector_migration_final_equivalencia.csv"
)
RH_WINDOW_START = datetime(2026, 12, 14, 2, 27, 16, tzinfo=timezone.utc)
RH_WINDOW_END = datetime(2026, 12, 14, 2, 29, 11, tzinfo=timezone.utc)

MANIFEST_FIELDS = (
    "phase",
    "io_numero",
    "liquidacion_general_id",
    "liquidacion_visitas_id",
    "liquidacion_origin",
    "link_id",
    "inspector_id",
    "cip",
    "cip_normalized",
    "inspector_name",
    "inspector_operacion_id",
    "created_at",
    "link_origin",
    "rh_source_match",
    "legacy_source_cip",
    "billed_by_inspector",
    "collision_kind",
    "recalculation_related",
    "action",
    "reason",
)


def _normalize_cip(value) -> str:
    digits = "".join(char for char in str(value or "") if char.isdigit())
    return (digits.lstrip("0") or "0") if digits else ""


def _load_rh_pairs(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        raise CommandError(f"RH equivalence file not found: {path}")
    with path.open(newline="", encoding="utf-8-sig") as stream:
        return {
            (row["LIQUIDACION_IO_ID"], _normalize_cip(row["CIP"]))
            for row in csv.DictReader(stream)
            if row.get("ESTADO") == "ASIGNADO"
            and row.get("LIQUIDACION_IO_ID")
            and row.get("CIP")
        }


def _load_legacy_cips(path: Path) -> dict[int, str]:
    if not path.exists():
        raise CommandError(f"Legacy IO source not found: {path}")
    _, source_rows = _read_tsv(path)
    result: dict[int, str] = {}
    for row_index, fields in enumerate(source_rows, start=2):
        row, _ = _parse_row(fields, row_index)
        if row.id_val is not None and row.cip is not None:
            result[row.id_val] = _normalize_cip(_normalize_legacy_cip(row.cip))
    return result


def _is_rh_import_link(link, rh_pairs: set[tuple[str, str]]) -> bool:
    cip = _normalize_cip(link.inspector.perfil_ingeniero.cip)
    return (
        RH_WINDOW_START <= link.created_at <= RH_WINDOW_END
        and link.inspector_operacion_id is None
        and (str(link.liquidacion_id), cip) in rh_pairs
    )


def _choose_one(links, source_cip: str, billed_ids: set) -> tuple[object | None, str]:
    candidates = [link for link in links if link.inspector_operacion_id is not None]
    if not candidates:
        candidates = list(links)

    source_matches = [
        link
        for link in candidates
        if source_cip
        and _normalize_cip(link.inspector.perfil_ingeniero.cip) == source_cip
    ]
    if len(source_matches) == 1:
        return source_matches[0], "LEGACY_SOURCE_CIP"

    normalized = {
        _normalize_cip(link.inspector.perfil_ingeniero.cip) for link in candidates
    }
    if len(normalized) == 1:
        canonical = [
            link
            for link in candidates
            if str(link.inspector.perfil_ingeniero.cip).strip()
            == next(iter(normalized)).zfill(6)
        ]
        if len(canonical) == 1:
            return canonical[0], "CANONICAL_SIX_DIGIT_CIP"

    billed = [link for link in candidates if link.inspector_id in billed_ids]
    if len(billed) == 1:
        return billed[0], "ONLY_BILLED_INSPECTOR"
    return None, "REVIEW_NO_CONSERVATIVE_WINNER"


class Command(BaseCommand):
    help = "Clean IO multi-inspector links with a pre-mutation CSV manifest."

    def add_arguments(self, parser):
        parser.add_argument("--phase", choices=("rh", "remaining"), required=True)
        parser.add_argument("--manifest", required=True)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--rh-equivalence", default=str(DEFAULT_RH_EQUIVALENCE))
        parser.add_argument("--legacy-data", default=str(DEFAULT_DATA_PATH))

    def handle(self, *args, **options):
        phase = options["phase"]
        manifest_path = Path(options["manifest"])
        if manifest_path.exists():
            raise CommandError(f"Manifest already exists: {manifest_path}")

        rh_pairs = _load_rh_pairs(Path(options["rh_equivalence"]))
        legacy_cips = _load_legacy_cips(Path(options["legacy_data"]))
        multi_ids = list(
            LiquidacionInspector.objects.values("liquidacion_id")
            .annotate(total=Count("id"))
            .filter(total__gt=1)
            .values_list("liquidacion_id", flat=True)
        )
        links = list(
            LiquidacionInspector.objects.filter(liquidacion_id__in=multi_ids)
            .select_related(
                "inspector__perfil_ingeniero",
                "liquidacion__liquidacion_general",
            )
            .order_by("liquidacion_id", "created_at", "id")
        )
        grouped = defaultdict(list)
        for link in links:
            grouped[link.liquidacion_id].append(link)

        manifest_rows = []
        delete_ids = []
        review_groups = 0
        affected_groups = 0
        expected_ids_by_lcv = {}

        for lcv_id, group in grouped.items():
            lg = group[0].liquidacion.liquidacion_general
            io = LiquidacionInspeccionObra.objects.filter(liquidacion_id=lg.id).first()
            io_numero = io.numero if io else None
            source_cip = legacy_cips.get(io_numero, "")
            rh_links = [link for link in group if _is_rh_import_link(link, rh_pairs)]

            if phase == "rh":
                if not rh_links:
                    continue
                affected_groups += 1
                old_links = [link for link in group if link not in rh_links]
                if old_links:
                    winners = set(old_links)
                    reason = "PRESERVE_PREEXISTING_ASSIGNMENT"
                else:
                    billed_ids = self._billed_inspector_ids(lcv_id)
                    winner, reason = _choose_one(rh_links, source_cip, billed_ids)
                    winners = {winner} if winner else set()
            else:
                affected_groups += 1
                billed_ids = self._billed_inspector_ids(lcv_id)
                winner, reason = _choose_one(group, source_cip, billed_ids)
                winners = {winner} if winner else set()

            if not winners:
                review_groups += 1
            expected_ids_by_lcv[str(lcv_id)] = {str(link.id) for link in group}
            distinct_cips = {
                _normalize_cip(link.inspector.perfil_ingeniero.cip) for link in group
            }
            collision_kind = (
                "DUPLICATE_NORMALIZED_CIP"
                if len(distinct_cips) == 1
                else "DISTINCT_PEOPLE"
            )

            for link in group:
                is_rh = _is_rh_import_link(link, rh_pairs)
                action = "KEEP" if link in winners else "DELETE"
                if not winners:
                    action = "REVIEW"
                if action == "DELETE":
                    delete_ids.append(link.id)
                profile = link.inspector.perfil_ingeniero
                billed = link.inspector_id in self._billed_inspector_ids(lcv_id)
                manifest_rows.append(
                    {
                        "phase": phase,
                        "io_numero": io_numero or "",
                        "liquidacion_general_id": lg.id,
                        "liquidacion_visitas_id": lcv_id,
                        "liquidacion_origin": "LEGACY" if lg.legacy else "NON_LEGACY",
                        "link_id": link.id,
                        "inspector_id": link.inspector_id,
                        "cip": profile.cip,
                        "cip_normalized": _normalize_cip(profile.cip),
                        "inspector_name": profile.nombre_completo,
                        "inspector_operacion_id": link.inspector_operacion_id or "",
                        "created_at": link.created_at.isoformat(),
                        "link_origin": (
                            "RH_IMPORT"
                            if is_rh
                            else "LEGACY_IO_IMPORT"
                            if lg.legacy
                            else "APPLICATION_OR_MIGRATION"
                        ),
                        "rh_source_match": is_rh,
                        "legacy_source_cip": source_cip,
                        "billed_by_inspector": billed,
                        "collision_kind": collision_kind,
                        "recalculation_related": False,
                        "action": action,
                        "reason": reason,
                    }
                )

        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("x", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS)
            writer.writeheader()
            writer.writerows(manifest_rows)

        self.stdout.write(
            f"phase={phase} multi_before={len(grouped)} affected={affected_groups} "
            f"delete={len(delete_ids)} review={review_groups} manifest={manifest_path}"
        )
        if review_groups:
            raise CommandError("Unresolved groups found; manifest written, no rows deleted.")
        if not options["apply"]:
            self.stdout.write("DRY-RUN: manifest written; database unchanged.")
            return

        with transaction.atomic():
            locked = list(
                LiquidacionInspector.objects.select_for_update().filter(
                    liquidacion_id__in=expected_ids_by_lcv
                )
            )
            current_by_lcv = defaultdict(set)
            for link in locked:
                current_by_lcv[str(link.liquidacion_id)].add(str(link.id))
            if dict(current_by_lcv) != expected_ids_by_lcv:
                raise CommandError("LiquidacionInspector state drifted after manifest creation.")
            LiquidacionInspector.objects.filter(id__in=delete_ids).delete()

        remaining_multi = (
            LiquidacionInspector.objects.values("liquidacion_id")
            .annotate(total=Count("id"))
            .filter(total__gt=1)
            .count()
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Applied {len(delete_ids)} deletions atomically; multi_after={remaining_multi}"
            )
        )

    @staticmethod
    def _billed_inspector_ids(lcv_id) -> set:
        return set(
            DetalleHonorarioInspector.objects.filter(
                liquidacion_por_categoria_visitas_id=lcv_id,
                recibo_mensual__isnull=False,
            ).values_list("recibo_mensual__inspector_id", flat=True)
        )
