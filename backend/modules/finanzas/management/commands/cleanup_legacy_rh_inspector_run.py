"""Back up and remove one proven legacy inspector RH import run."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone as datetime_timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from modules.finanzas.domain.models.detalle_honorario_inspector import (
    DetalleHonorarioInspector,
)
from modules.finanzas.domain.models.registro_pago_inspector import RegistroPagoInspector
from modules.finanzas.domain.models.recibo_honorario_inspector_mensual import (
    ReciboHonorarioInspectorMensual,
)
from modules.liquidaciones.domain.models.inspector import (
    InspectorOperacion,
    LiquidacionInspector,
)


DEFAULT_CREATED_FROM = "2026-12-14T02:27:16Z"
DEFAULT_CREATED_TO = "2026-12-14T02:29:12Z"
DEFAULT_MANIFEST = (
    Path(__file__).resolve().parents[5]
    / "result"
    / "IO"
    / "rh_inspector_run_20261214_manifest.json"
)
EXPECTED_COUNTS = {
    "receipts": 78,
    "details": 403,
    "receipt_payments": 403,
    "receipt_visits": 981,
    "opening_payments": 286,
    "opening_visits": 4193,
}


def _parse_aware_datetime(value: str, option: str) -> datetime:
    parsed = parse_datetime(value)
    if parsed is None:
        raise CommandError(f"{option} debe ser una fecha ISO-8601")
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, datetime_timezone.utc)
    return parsed.astimezone(datetime_timezone.utc)


def _json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    return value


def _snapshot(queryset) -> list[dict]:
    rows = []
    for instance in queryset.order_by("id"):
        rows.append(
            {
                field.attname: _json_value(getattr(instance, field.attname))
                for field in instance._meta.concrete_fields
            }
        )
    return rows


def _manifest_hash(payload: dict) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _ids(rows: list[dict]) -> list[str]:
    return [row["id"] for row in rows]


class Command(BaseCommand):
    help = (
        "Backs up and removes only the inspector RH run in a proven creation "
        "window. Dry-run by default; --apply requires the existing manifest."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--manifest-path", default=str(DEFAULT_MANIFEST))
        parser.add_argument("--created-from", default=DEFAULT_CREATED_FROM)
        parser.add_argument("--created-to", default=DEFAULT_CREATED_TO)
        for name, default in EXPECTED_COUNTS.items():
            parser.add_argument(
                f"--expected-{name.replace('_', '-')}",
                type=int,
                default=default,
            )

    def _scope(self, created_from: datetime, created_to: datetime) -> dict:
        receipts = ReciboHonorarioInspectorMensual.objects.filter(
            created_at__gte=created_from,
            created_at__lt=created_to,
        )
        details = DetalleHonorarioInspector.objects.filter(
            recibo_mensual__in=receipts
        )
        receipt_payments = RegistroPagoInspector.objects.filter(
            recibo_mensual__in=receipts
        )
        opening_payments = RegistroPagoInspector.objects.filter(
            recibo_mensual__isnull=True,
            created_at__gte=created_from,
            created_at__lt=created_to,
        )

        marker_ids = set()
        for liquidacion_id, inspector_id in details.values_list(
            "liquidacion_por_categoria_visitas_id",
            "recibo_mensual__inspector_id",
        ).distinct():
            marker_ids.update(
                LiquidacionInspector.objects.filter(
                    liquidacion_id=liquidacion_id,
                    inspector_id=inspector_id,
                ).values_list("id", flat=True)
            )

        return {
            "receipts": _snapshot(receipts),
            "details": _snapshot(details),
            "receipt_payments": _snapshot(receipt_payments),
            "opening_payments": _snapshot(opening_payments),
            "liquidacion_inspector_markers": _snapshot(
                LiquidacionInspector.objects.filter(id__in=marker_ids)
            ),
        }

    @staticmethod
    def _counts(backup: dict) -> dict:
        return {
            "receipts": len(backup["receipts"]),
            "details": len(backup["details"]),
            "receipt_payments": len(backup["receipt_payments"]),
            "receipt_visits": sum(
                row["inspecciones_pagadas"] for row in backup["receipt_payments"]
            ),
            "opening_payments": len(backup["opening_payments"]),
            "opening_visits": sum(
                row["inspecciones_pagadas"] for row in backup["opening_payments"]
            ),
        }

    def _build_manifest(
        self,
        created_from: datetime,
        created_to: datetime,
        expected_counts: dict,
    ) -> dict:
        backup = self._scope(created_from, created_to)
        counts = self._counts(backup)
        if counts != expected_counts:
            raise CommandError(
                "El alcance temporal no coincide con la corrida confirmada: "
                f"actual={counts}, esperado={expected_counts}. No se escribio "
                "manifiesto ni se mutara la base."
            )

        db = settings.DATABASES["default"]
        payload = {
            "schema_version": 1,
            "database": {
                "name": str(db.get("NAME", "")),
                "host": str(db.get("HOST", "")),
                "port": str(db.get("PORT", "")),
            },
            "scope": {
                "created_from_inclusive": created_from.isoformat(),
                "created_to_exclusive": created_to.isoformat(),
            },
            "expected_counts": expected_counts,
            "backup": backup,
        }
        return {
            **payload,
            "scope_sha256": _manifest_hash(payload),
            "generated_at": timezone.now().isoformat(),
        }

    @staticmethod
    def _load_manifest(path: Path) -> dict:
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f"No se pudo leer el manifiesto {path}: {exc}") from exc
        payload = {
            key: value
            for key, value in manifest.items()
            if key not in {"scope_sha256", "generated_at"}
        }
        if manifest.get("scope_sha256") != _manifest_hash(payload):
            raise CommandError("El manifiesto fue modificado o esta corrupto (SHA-256 invalido)")
        return manifest

    @staticmethod
    def _validate_database(manifest: dict):
        db = settings.DATABASES["default"]
        current = {
            "name": str(db.get("NAME", "")),
            "host": str(db.get("HOST", "")),
            "port": str(db.get("PORT", "")),
        }
        if manifest["database"] != current:
            raise CommandError(
                f"El manifiesto pertenece a otra base: {manifest['database']} != {current}"
            )

    @staticmethod
    def _current_target_counts(backup: dict) -> dict:
        receipt_ids = _ids(backup["receipts"])
        detail_ids = _ids(backup["details"])
        receipt_payment_ids = _ids(backup["receipt_payments"])
        opening_ids = _ids(backup["opening_payments"])
        return {
            "receipts": ReciboHonorarioInspectorMensual.objects.filter(
                id__in=receipt_ids
            ).count(),
            "details": DetalleHonorarioInspector.objects.filter(
                id__in=detail_ids
            ).count(),
            "receipt_payments": RegistroPagoInspector.objects.filter(
                id__in=receipt_payment_ids
            ).count(),
            "opening_payments": RegistroPagoInspector.objects.filter(
                id__in=opening_ids
            ).count(),
        }

    @staticmethod
    def _recalculate_markers(marker_rows: list[dict]):
        for marker_row in marker_rows:
            link = LiquidacionInspector.objects.filter(id=marker_row["id"]).first()
            if link is None:
                continue
            latest = (
                RegistroPagoInspector.objects.filter(
                    liquidacion_por_categoria_visitas_id=link.liquidacion_id,
                    recibo_mensual__inspector_id=link.inspector_id,
                )
                .exclude(recibo_mensual__isnull=True)
                .order_by("-periodo", "-mes", "-created_at")
                .first()
            )
            new_period = latest.periodo if latest else None
            new_month = latest.mes if latest else None
            if (link.periodo, link.mes) != (new_period, new_month):
                link.periodo = new_period
                link.mes = new_month
                link.save(update_fields=["periodo", "mes", "updated_at"])

    def handle(self, *args, **options):
        apply = bool(options["apply"])
        manifest_path = Path(options["manifest_path"])
        created_from = _parse_aware_datetime(options["created_from"], "--created-from")
        created_to = _parse_aware_datetime(options["created_to"], "--created-to")
        if created_from >= created_to:
            raise CommandError("--created-from debe ser anterior a --created-to")
        expected_counts = {
            name: options[f"expected_{name}"] for name in EXPECTED_COUNTS
        }

        if apply:
            if not manifest_path.exists():
                raise CommandError(
                    "--apply exige un manifiesto existente generado por el dry-run"
                )
            manifest = self._load_manifest(manifest_path)
            self._validate_database(manifest)
        else:
            manifest = self._build_manifest(
                created_from,
                created_to,
                expected_counts,
            )
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        backup = manifest["backup"]
        counts = self._counts(backup)
        self.stdout.write(f"Mode: {'APPLY' if apply else 'DRY-RUN'}")
        self.stdout.write(f"Manifest: {manifest_path}")
        self.stdout.write(f"SHA-256: {manifest['scope_sha256']}")
        self.stdout.write(f"Scope counts: {counts}")
        self.stdout.write(
            "LiquidacionInspector markers backed up: "
            f"{len(backup['liquidacion_inspector_markers'])}"
        )

        if not apply:
            self.stdout.write("DRY-RUN: backup written; database unchanged.")
            return

        target_counts = self._current_target_counts(backup)
        expected_current = {
            "receipts": len(backup["receipts"]),
            "details": len(backup["details"]),
            "receipt_payments": len(backup["receipt_payments"]),
            "opening_payments": len(backup["opening_payments"]),
        }
        if not any(target_counts.values()):
            self.stdout.write("Manifest already applied: no target IDs remain.")
            return
        if target_counts != expected_current:
            raise CommandError(
                "Estado parcial o deriva detectada; se aborta sin borrar: "
                f"actual={target_counts}, esperado={expected_current}"
            )

        inspector_operations_before = InspectorOperacion.objects.count()
        receipt_ids = _ids(backup["receipts"])
        opening_ids = _ids(backup["opening_payments"])
        with transaction.atomic():
            list(
                ReciboHonorarioInspectorMensual.objects.select_for_update().filter(
                    id__in=receipt_ids
                )
            )
            list(
                RegistroPagoInspector.objects.select_for_update().filter(
                    id__in=opening_ids
                )
            )
            RegistroPagoInspector.objects.filter(id__in=opening_ids).delete()
            ReciboHonorarioInspectorMensual.objects.filter(id__in=receipt_ids).delete()
            self._recalculate_markers(backup["liquidacion_inspector_markers"])

            remaining = self._current_target_counts(backup)
            if any(remaining.values()):
                raise CommandError(
                    f"La limpieza dejo IDs del manifiesto: {remaining}; rollback"
                )
            if InspectorOperacion.objects.count() != inspector_operations_before:
                raise CommandError("InspectorOperacion cambio durante la limpieza; rollback")

        self.stdout.write(
            "Cleanup applied atomically: "
            f"{counts['receipts']} RH, {counts['details']} details, "
            f"{counts['receipt_payments']} receipt payments and "
            f"{counts['opening_payments']} opening payments removed. "
            "InspectorOperacion unchanged."
        )
