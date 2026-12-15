"""Generate a full-database DML sync patch.

Every row that exists in the source (corrected) database is upserted into the
target. Rows that exist only in the target are preserved: they are the records
created in production after the source snapshot.

The patch is DML only: no DDL, no CREATE EXTENSION, no dblink, no superuser
privileges. All foreign keys are deferrable, so tables are loaded in arbitrary
order inside one transaction and validated at COMMIT.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2.extras import register_uuid


#: Runtime/session state that must never be pushed from a snapshot.
EXCLUDED_TABLES = frozenset(
    {
        "django_session",
        "django_q_ormq",
        "django_q_task",
        "django_q_schedule",
        "django_admin_log",
        "django_migrations",
        "token_blacklist_blacklistedtoken",
        "token_blacklist_outstandingtoken",
    }
)


#: Verified duplicate inspector records removed from the corrected database.
#: They were orphaned (no IO links, no RH, no delegate/proyectista references)
#: and duplicated the padded CIP profiles 013648 / 018108.
EXPLICIT_DELETES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "liquidaciones_inspectoroperacion",
        (
            "d7225566-ce9d-4cd6-9e5e-7a394af89f67",
            "f4161a45-bc02-469d-9803-c936874791cc",
        ),
    ),
    (
        "liquidaciones_inspector",
        (
            "1f1b7fe8-cdf0-4b14-86a2-432b01461399",
            "0565a723-7019-4655-a8d0-13fd50a10743",
        ),
    ),
    (
        "usuarios_perfilingeniero",
        (
            "01ac8650-5007-483f-8f0d-d9696882944a",
            "a2c29551-fe8e-49ea-86a9-d5696bb3ccd5",
        ),
    ),
)


@dataclass(frozen=True)
class Table:
    name: str
    key_columns: tuple[str, ...]
    columns: tuple[str, ...]


def _fetch_tables(connection) -> list[Table]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname,
                   ARRAY(
                       SELECT a.attname
                       FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                       JOIN pg_attribute a
                         ON a.attrelid = c.oid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS key_columns,
                   ARRAY(
                       SELECT a.attname
                       FROM pg_attribute a
                       WHERE a.attrelid = c.oid
                         AND a.attnum > 0
                         AND NOT a.attisdropped
                       ORDER BY a.attnum
                   ) AS columns
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_constraint con ON con.conrelid = c.oid AND con.contype = 'p'
            WHERE n.nspname = 'public' AND c.relkind = 'r'
            ORDER BY c.relname
            """
        )
        return [
            Table(row[0], tuple(row[1]), tuple(row[2])) for row in cursor.fetchall()
        ]


def _rows_by_key(connection, table: Table, key_columns: tuple[str, ...]):
    """Return {key_tuple: full_row_tuple} for the requested key columns."""
    select_columns = ", ".join(f'"{column}"' for column in table.columns)
    order_columns = ", ".join(f'"{column}"' for column in key_columns)
    key_indexes = tuple(table.columns.index(column) for column in key_columns)
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT {select_columns} FROM "{table.name}" ORDER BY {order_columns}')
        return {tuple(row[index] for index in key_indexes): row for row in cursor.fetchall()}


def _literal(cursor, value: Any) -> str:
    return cursor.mogrify("%s", (value,)).decode("utf-8")


def _chunks(items: list[Any], size: int = 200):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _upsert_statements(
    cursor, table: Table, rows: list[tuple[Any, ...]]
) -> list[str]:
    if not rows:
        return []
    quoted_columns = ", ".join(f'"{column}"' for column in table.columns)
    key_columns = set(table.key_columns)
    update_columns = [column for column in table.columns if column not in key_columns]
    conflict_target = ", ".join(f'"{column}"' for column in table.key_columns)
    if update_columns:
        update_sql = ", ".join(
            f'"{column}" = EXCLUDED."{column}"' for column in update_columns
        )
        conflict_sql = f"ON CONFLICT ({conflict_target}) DO UPDATE SET {update_sql}"
    else:
        conflict_sql = f"ON CONFLICT ({conflict_target}) DO NOTHING"

    statements = []
    for chunk in _chunks(rows):
        values = ",\n    ".join(
            "(" + ", ".join(_literal(cursor, value) for value in row) + ")"
            for row in chunk
        )
        statements.append(
            f'INSERT INTO "{table.name}" ({quoted_columns}) VALUES\n    {values}\n{conflict_sql};'
        )
    return statements


def _contaminated_link_ids(source, target) -> list[Any]:
    """Target-only inspector links whose LCV also exists in the source.

    Those links are leftovers of the contaminated import: the corrected source
    already resolved that LCV to a single inspector. Links pointing at LCVs
    that exist only in the target belong to new production liquidations and
    must be preserved.
    """
    with source.cursor() as cursor:
        cursor.execute("SELECT id FROM liquidaciones_liquidacionporcategoriavisitas")
        source_lcv_ids = {row[0] for row in cursor.fetchall()}
    with target.cursor() as cursor:
        cursor.execute(
            "SELECT id, liquidacion_id FROM liquidaciones_liquidacioninspector"
        )
        target_links = cursor.fetchall()
    with source.cursor() as cursor:
        cursor.execute("SELECT id FROM liquidaciones_liquidacioninspector")
        source_link_ids = {row[0] for row in cursor.fetchall()}

    return [
        link_id
        for link_id, lcv_id in target_links
        if link_id not in source_link_ids and lcv_id in source_lcv_ids
    ]


def generate(source_dsn: str, target_dsn: str, output: Path, summary_output: Path) -> dict[str, Any]:
    register_uuid()
    source = psycopg2.connect(source_dsn)
    target = psycopg2.connect(target_dsn)
    source.autocommit = True
    target.autocommit = True

    try:
        tables = [
            table
            for table in _fetch_tables(source)
            if table.name not in EXCLUDED_TABLES
        ]
        target_tables = {table.name for table in _fetch_tables(target)}
        missing = sorted({table.name for table in tables} - target_tables)
        if missing:
            raise RuntimeError(f"Target is missing tables: {missing}")

        statements = [
            "\\set ON_ERROR_STOP on",
            "BEGIN;",
            "SET CONSTRAINTS ALL DEFERRED;",
            "SET LOCAL lock_timeout = '15s';",
            "SET LOCAL statement_timeout = '30min';",
        ]
        summary: dict[str, Any] = {
            "tables": {},
            "totals": {"upserts": 0, "preserved": 0, "deleted_links": 0},
        }

        contaminated_link_ids = _contaminated_link_ids(source, target)
        with source.cursor() as source_cursor:
            for chunk in _chunks(contaminated_link_ids):
                values = ", ".join(_literal(source_cursor, value) for value in chunk)
                statements.append(
                    "DELETE FROM liquidaciones_liquidacioninspector "
                    f"WHERE id IN ({values});"
                )
            for table_name, row_ids in EXPLICIT_DELETES:
                values = ", ".join(
                    _literal(source_cursor, value) for value in row_ids
                )
                statements.append(f'DELETE FROM "{table_name}" WHERE id IN ({values});')
        summary["totals"]["deleted_links"] = len(contaminated_link_ids)
        summary["deleted_link_ids"] = [str(value) for value in contaminated_link_ids]
        summary["explicit_deletes"] = {
            table_name: list(row_ids) for table_name, row_ids in EXPLICIT_DELETES
        }

        with source.cursor() as source_cursor:
            for table in tables:
                source_rows = _rows_by_key(source, table, table.key_columns)
                target_rows = _rows_by_key(target, table, table.key_columns)

                changed_rows = [
                    row
                    for key, row in source_rows.items()
                    if key not in target_rows or target_rows[key] != row
                ]
                preserved = len(set(target_rows) - set(source_rows))

                statements.extend(
                    _upsert_statements(source_cursor, table, changed_rows)
                )
                summary["tables"][table.name] = {
                    "source_rows": len(source_rows),
                    "upserts": len(changed_rows),
                    "target_only_preserved": preserved,
                }
                summary["totals"]["upserts"] += len(changed_rows)
                summary["totals"]["preserved"] += preserved

        statements.append("COMMIT;")

        # newline="" keeps LF inside multiline literals (descripcion_legacy).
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
    print(json.dumps(summary["totals"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
