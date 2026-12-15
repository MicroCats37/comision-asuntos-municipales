"""Generate a DML-only SQL patch from corrected IO/RH data.

The source is the corrected test database and the target is a restored copy of
production. Target-only liquidations are outside every synchronization scope and
are therefore preserved.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2.extras import register_uuid


@dataclass(frozen=True)
class TableScope:
    table: str
    ids: tuple[Any, ...]
    delete_target_only: bool = False
    update_existing: bool = True


def _ids(connection, query: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        return tuple(row[0] for row in cursor.fetchall())


def _rows(connection, table: str, ids: tuple[Any, ...]):
    if not ids:
        return (), {}
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT * FROM "{table}" WHERE id = ANY(%s) ORDER BY id', (list(ids),))
        columns = tuple(description.name for description in cursor.description)
        id_index = columns.index("id")
        rows = {row[id_index]: row for row in cursor.fetchall()}
    return columns, rows


def _literal(cursor, value: Any) -> str:
    return cursor.mogrify("%s", (value,)).decode("utf-8")


def _chunks(items: list[Any], size: int = 200):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _upsert_sql(cursor, table: str, columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> list[str]:
    if not rows:
        return []
    quoted_columns = ", ".join(f'"{column}"' for column in columns)
    update_columns = [column for column in columns if column != "id"]
    update_sql = ", ".join(
        f'"{column}" = EXCLUDED."{column}"' for column in update_columns
    )
    statements = []
    for chunk in _chunks(rows):
        values = ",\n    ".join(
            "(" + ", ".join(_literal(cursor, value) for value in row) + ")"
            for row in chunk
        )
        statements.append(
            f'INSERT INTO "{table}" ({quoted_columns}) VALUES\n    {values}\n'
            f'ON CONFLICT (id) DO UPDATE SET {update_sql};'
        )
    return statements


def _delete_sql(cursor, table: str, ids: list[Any]) -> list[str]:
    statements = []
    for chunk in _chunks(ids):
        values = ", ".join(_literal(cursor, value) for value in chunk)
        statements.append(f'DELETE FROM "{table}" WHERE id IN ({values});')
    return statements


def _assertion_block(
    rh_ids: tuple[Any, ...],
    detail_ids: tuple[Any, ...],
    payment_ids: tuple[Any, ...],
    preserved_general_ids: tuple[Any, ...],
) -> str:
    def array(values: tuple[Any, ...]) -> str:
        return ", ".join(f"'{value}'::uuid" for value in values)

    return f"""
DO $$
BEGIN
    IF (SELECT count(*) FROM finanzas_recibohonorarioinspectormensual WHERE id = ANY(ARRAY[{array(rh_ids)}])) <> {len(rh_ids)} THEN
        RAISE EXCEPTION 'RH synchronization count mismatch';
    END IF;
    IF (SELECT count(*) FROM finanzas_detallehonorarioinspector WHERE id = ANY(ARRAY[{array(detail_ids)}])) <> {len(detail_ids)} THEN
        RAISE EXCEPTION 'RH detail synchronization count mismatch';
    END IF;
    IF (SELECT count(*) FROM finanzas_registropagoinspector WHERE id = ANY(ARRAY[{array(payment_ids)}])) <> {len(payment_ids)} THEN
        RAISE EXCEPTION 'Inspector payment synchronization count mismatch';
    END IF;
    IF EXISTS (
        SELECT 1 FROM liquidaciones_liquidacioninspector
        GROUP BY liquidacion_id HAVING count(DISTINCT inspector_id) > 1
    ) THEN
        RAISE EXCEPTION 'At least one IO still has multiple inspectors';
    END IF;
    IF (SELECT count(*) FROM liquidaciones_liquidaciongeneral WHERE id = ANY(ARRAY[{array(preserved_general_ids)}])) <> {len(preserved_general_ids)} THEN
        RAISE EXCEPTION 'A production-only liquidation was not preserved';
    END IF;
END;
$$;
""".strip()


def generate(source_dsn: str, target_dsn: str, output: Path, summary_output: Path) -> dict[str, Any]:
    register_uuid()
    source = psycopg2.connect(source_dsn)
    target = psycopg2.connect(target_dsn)
    source.autocommit = True
    target.autocommit = True

    try:
        source_general_ids = _ids(
            source,
            "SELECT liquidacion_id FROM liquidaciones_liquidacioninspeccionobra ORDER BY liquidacion_id",
        )
        source_lcv_ids = _ids(
            source,
            "SELECT id FROM liquidaciones_liquidacionporcategoriavisitas ORDER BY id",
        )
        source_io_specific_ids = _ids(
            source,
            "SELECT id FROM liquidaciones_liquidacioninspeccionobra WHERE liquidacion_id = ANY(%s) ORDER BY id",
            (list(source_general_ids),),
        )
        source_project_ids = _ids(
            source,
            "SELECT DISTINCT proyecto_id FROM liquidaciones_liquidaciongeneral WHERE id = ANY(%s) ORDER BY proyecto_id",
            (list(source_general_ids),),
        )
        source_contact_ids = _ids(
            source,
            "SELECT DISTINCT contacto_id FROM liquidaciones_liquidaciongeneral WHERE id = ANY(%s) AND contacto_id IS NOT NULL ORDER BY contacto_id",
            (list(source_general_ids),),
        )
        source_entity_ids = _ids(
            source,
            "SELECT DISTINCT entidad_id FROM liquidaciones_proyecto WHERE id = ANY(%s) AND entidad_id IS NOT NULL ORDER BY entidad_id",
            (list(source_project_ids),),
        )
        source_inspector_link_ids = _ids(
            source,
            "SELECT id FROM liquidaciones_liquidacioninspector WHERE liquidacion_id = ANY(%s) ORDER BY id",
            (list(source_lcv_ids),),
        )
        target_inspector_link_ids = _ids(
            target,
            "SELECT id FROM liquidaciones_liquidacioninspector WHERE liquidacion_id = ANY(%s) ORDER BY id",
            (list(source_lcv_ids),),
        )
        inspector_link_scope_ids = tuple(
            sorted(set(source_inspector_link_ids) | set(target_inspector_link_ids), key=str)
        )
        source_inspector_ids = _ids(
            source,
            "SELECT DISTINCT inspector_id FROM liquidaciones_liquidacioninspector WHERE id = ANY(%s) ORDER BY inspector_id",
            (list(source_inspector_link_ids),),
        )
        source_operation_ids = _ids(
            source,
            "SELECT DISTINCT inspector_operacion_id FROM liquidaciones_liquidacioninspector WHERE id = ANY(%s) AND inspector_operacion_id IS NOT NULL ORDER BY inspector_operacion_id",
            (list(source_inspector_link_ids),),
        )
        source_profile_ids = _ids(
            source,
            "SELECT DISTINCT perfil_ingeniero_id FROM liquidaciones_inspector WHERE id = ANY(%s) ORDER BY perfil_ingeniero_id",
            (list(source_inspector_ids),),
        )
        source_specialty_ids = _ids(
            source,
            "SELECT DISTINCT especialidad_id FROM usuarios_perfilingeniero WHERE id = ANY(%s) AND especialidad_id IS NOT NULL ORDER BY especialidad_id",
            (list(source_profile_ids),),
        )
        source_chapter_ids = _ids(
            source,
            "SELECT DISTINCT capitulo_id FROM usuarios_perfilingeniero WHERE id = ANY(%s) AND capitulo_id IS NOT NULL ORDER BY capitulo_id",
            (list(source_profile_ids),),
        )
        source_scale_ids = _ids(
            source,
            "SELECT DISTINCT escala_descuento_id FROM finanzas_recibohonorarioinspectormensual WHERE escala_descuento_id IS NOT NULL ORDER BY escala_descuento_id",
        )
        source_rh_ids = _ids(source, "SELECT id FROM finanzas_recibohonorarioinspectormensual ORDER BY id")
        source_detail_ids = _ids(source, "SELECT id FROM finanzas_detallehonorarioinspector ORDER BY id")
        source_payment_ids = _ids(source, "SELECT id FROM finanzas_registropagoinspector ORDER BY id")
        source_continuity_ids = _ids(
            source,
            "SELECT id FROM liquidaciones_liquidacioncontinuidadvisitas WHERE liquidacion_visitas_id = ANY(%s) ORDER BY id",
            (list(source_lcv_ids),),
        )
        source_comprobante_ids = _ids(
            source,
            "SELECT id FROM liquidaciones_liquidacioncomprobante WHERE liquidacion_general_id = ANY(%s) ORDER BY id",
            (list(source_general_ids),),
        )
        source_range_ids = _ids(
            source,
            "SELECT id FROM finanzas_rangodescuentoinspector WHERE escala_id = ANY(%s) ORDER BY id",
            (list(source_scale_ids),),
        )

        target_only_general_ids = _ids(
            target,
            "SELECT id FROM liquidaciones_liquidaciongeneral WHERE NOT (id = ANY(%s)) ORDER BY id",
            (list(_ids(source, "SELECT id FROM liquidaciones_liquidaciongeneral")),),
        )

        scopes = (
            TableScope("entidades_entidad", source_entity_ids),
            TableScope("entidades_contacto", source_contact_ids),
            TableScope("liquidaciones_proyecto", source_project_ids),
            TableScope("liquidaciones_liquidaciongeneral", source_general_ids),
            TableScope("usuarios_capitulo", source_chapter_ids, update_existing=False),
            TableScope("usuarios_especialidadingeniero", source_specialty_ids, update_existing=False),
            TableScope("usuarios_perfilingeniero", source_profile_ids, update_existing=False),
            TableScope("liquidaciones_inspector", source_inspector_ids),
            TableScope("liquidaciones_inspectoroperacion", source_operation_ids),
            TableScope("finanzas_escaladescuentoinspector", source_scale_ids),
            TableScope("finanzas_rangodescuentoinspector", source_range_ids),
            TableScope("liquidaciones_liquidacioninspeccionobra", source_io_specific_ids),
            TableScope("liquidaciones_liquidacionporcategoriavisitas", source_lcv_ids),
            TableScope("liquidaciones_liquidacioncontinuidadvisitas", source_continuity_ids),
            TableScope("liquidaciones_liquidacioncomprobante", source_comprobante_ids),
            TableScope("liquidaciones_liquidacioninspector", inspector_link_scope_ids, True),
            TableScope("finanzas_recibohonorarioinspectormensual", source_rh_ids),
            TableScope("finanzas_detallehonorarioinspector", source_detail_ids),
            TableScope("finanzas_registropagoinspector", source_payment_ids),
        )

        statements = [
            "\\set ON_ERROR_STOP on",
            "BEGIN;",
            "SET LOCAL lock_timeout = '15s';",
            "SET LOCAL statement_timeout = '15min';",
        ]
        summary: dict[str, Any] = {
            "source_io": len(source_general_ids),
            "source_rh": len(source_rh_ids),
            "source_details": len(source_detail_ids),
            "source_payments": len(source_payment_ids),
            "preserved_target_only_liquidations": [str(value) for value in target_only_general_ids],
            "tables": {},
        }

        with source.cursor() as source_cursor:
            for scope in scopes:
                source_columns, source_rows = _rows(source, scope.table, scope.ids)
                target_columns, target_rows = _rows(target, scope.table, scope.ids)
                if source_columns and target_columns and source_columns != target_columns:
                    raise RuntimeError(f"Column mismatch for {scope.table}")
                columns = source_columns or target_columns
                changed_rows = [
                    row
                    for row_id, row in source_rows.items()
                    if row_id not in target_rows
                    or (scope.update_existing and target_rows[row_id] != row)
                ]
                changed_columns: Counter[str] = Counter()
                for row_id, row in source_rows.items():
                    target_row = target_rows.get(row_id)
                    if target_row is None:
                        changed_columns["__missing__"] += 1
                        continue
                    for index, column in enumerate(columns):
                        if row[index] != target_row[index]:
                            changed_columns[column] += 1
                target_only_ids = sorted(set(target_rows) - set(source_rows), key=str)
                if scope.delete_target_only:
                    statements.extend(_delete_sql(source_cursor, scope.table, target_only_ids))
                statements.extend(_upsert_sql(source_cursor, scope.table, columns, changed_rows))
                summary["tables"][scope.table] = {
                    "source_rows": len(source_rows),
                    "upserts": len(changed_rows),
                    "deletes": len(target_only_ids) if scope.delete_target_only else 0,
                    "changed_columns": dict(changed_columns.most_common()),
                }

        statements.append(
            _assertion_block(
                source_rh_ids,
                source_detail_ids,
                source_payment_ids,
                target_only_general_ids,
            )
        )
        statements.append("COMMIT;")
        # newline="" evita la traduccion CRLF de Windows: los literales
        # multilinea (descripcion_legacy) deben conservar LF exacto.
        with output.open("w", encoding="utf-8", newline="") as handle:
            handle.write("\n\n".join(statements) + "\n")
        with summary_output.open("w", encoding="utf-8", newline="") as handle:
            handle.write(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
        return summary
    finally:
        source.close()
        target.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dsn", required=True)
    parser.add_argument("--target-dsn", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary-output", type=Path, required=True)
    args = parser.parse_args()
    summary = generate(args.source_dsn, args.target_dsn, args.output, args.summary_output)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
