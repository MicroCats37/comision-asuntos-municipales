"""Report and repair stale simple_history sequences.

Loading rows with explicit ``history_id`` values does not advance the
underlying sequence, so the next application insert can collide. This script
reports tables whose sequence is behind ``MAX(history_id)`` and can emit or
apply the matching ``setval`` statements.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg2


def history_tables(cursor) -> list[str]:
    cursor.execute(
        """
        SELECT table_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND column_name = 'history_id'
        ORDER BY table_name
        """
    )
    return [row[0] for row in cursor.fetchall()]


def sequence_state(cursor, table: str) -> tuple[int, int | None, bool | None, str | None]:
    """Return (max history_id, sequence last_value, is_called, sequence_name).

    ``pg_sequences`` does not expose ``is_called``, and comparing only
    ``last_value`` against ``MAX(history_id)`` yields false positives: a
    sequence sitting exactly at the maximum still hands out ``max + 1``.
    The real sequence name is resolved with ``pg_get_serial_sequence``
    because PostgreSQL truncates identifiers to 63 bytes.
    """
    cursor.execute(f'SELECT COALESCE(MAX(history_id), 0) FROM "{table}"')
    max_id = cursor.fetchone()[0]
    cursor.execute(
        "SELECT pg_get_serial_sequence(%s, 'history_id')",
        (f'public."{table}"',),
    )
    row = cursor.fetchone()
    sequence_name = row[0] if row else None
    if not sequence_name:
        return max_id, None, None, None
    cursor.execute(f"SELECT last_value, is_called FROM {sequence_name}")
    state = cursor.fetchone()
    if state is None:
        return max_id, None, None, sequence_name
    return max_id, state[0], state[1], sequence_name


def is_stale(max_id: int, last_value: int, is_called: bool) -> bool:
    """True when the next nextval() would return a value already in use."""
    if is_called:
        return last_value < max_id
    return last_value <= max_id


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    connection = psycopg2.connect(args.dsn)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            tables = history_tables(cursor)
            stale: list[tuple[str, int, int, str]] = []
            for table in tables:
                max_id, last_value, is_called, sequence_name = sequence_state(cursor, table)
                if last_value is None or is_called is None or sequence_name is None:
                    continue
                if is_stale(max_id, last_value, is_called):
                    stale.append((table, max_id, last_value, sequence_name))

            print(f"tablas_con_history_id: {len(tables)}")
            print(f"secuencias_atrasadas: {len(stale)}")
            for table, max_id, last_value, _ in stale:
                print(f"  {table}: max={max_id} seq={last_value}")

            statements = [
                f"SELECT setval('{sequence_name}', {max_id}, true);"
                for _, max_id, _, sequence_name in stale
            ]
            if args.output:
                with args.output.open("w", encoding="utf-8", newline="") as handle:
                    handle.write("\n".join(statements) + "\n")
                print(f"sql_escrito: {args.output}")

            if args.apply and statements:
                for statement in statements:
                    cursor.execute(statement)
                print(f"secuencias_corregidas: {len(statements)}")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
