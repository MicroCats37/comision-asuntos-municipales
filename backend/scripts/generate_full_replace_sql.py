"""Generate a DML-only full replacement SQL for a database.

The file deletes every row and reloads the source data with COPY blocks. It
contains no DDL, so it can be applied with a role that only holds SELECT,
INSERT, UPDATE and DELETE on the tables. All foreign keys in this schema are
deferrable, so table order does not matter inside the transaction.

Sequences are written to a separate file because ``setval`` may require
privileges the data role does not have.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg2


def fetch_tables(cursor) -> list[tuple[str, list[str]]]:
    cursor.execute(
        """
        SELECT c.relname,
               ARRAY(
                   SELECT a.attname
                   FROM pg_attribute a
                   WHERE a.attrelid = c.oid
                     AND a.attnum > 0
                     AND NOT a.attisdropped
                   ORDER BY a.attnum
               )
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r'
        ORDER BY c.relname
        """
    )
    return [(row[0], list(row[1])) for row in cursor.fetchall()]


def fetch_sequences(cursor) -> list[tuple[str, str]]:
    cursor.execute(
        """
        SELECT table_name, column_name,
               pg_get_serial_sequence(quote_ident(table_name), column_name)
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND (column_default LIKE 'nextval%' OR is_identity = 'YES')
        ORDER BY table_name, column_name
        """
    )
    return [(row[0], row[2]) for row in cursor.fetchall() if row[2]]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sequences-output", type=Path, required=True)
    args = parser.parse_args()

    connection = psycopg2.connect(args.dsn)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            tables = fetch_tables(cursor)

            with args.output.open("w", encoding="utf-8", newline="") as handle:
                handle.write("\\set ON_ERROR_STOP on\n")
                handle.write("BEGIN;\n")
                handle.write("SET CONSTRAINTS ALL DEFERRED;\n")
                handle.write("SET LOCAL lock_timeout = '15s';\n")
                handle.write("SET LOCAL statement_timeout = '60min';\n\n")

                for name, _ in tables:
                    handle.write(f'DELETE FROM "{name}";\n')
                handle.write("\n")

                for name, columns in tables:
                    column_list = ", ".join(f'"{column}"' for column in columns)
                    handle.write(f'COPY "{name}" ({column_list}) FROM stdin;\n')
                    cursor.copy_expert(
                        f'COPY "{name}" ({column_list}) TO STDOUT', handle
                    )
                    handle.write("\\.\n\n")

                handle.write("COMMIT;\n")

            sequences = fetch_sequences(cursor)
            with args.sequences_output.open("w", encoding="utf-8", newline="") as handle:
                handle.write("-- Sincronizacion de secuencias tras la carga.\n")
                handle.write("-- Requiere permiso UPDATE sobre cada secuencia.\n")
                for _, sequence_name in sequences:
                    cursor.execute(f"SELECT last_value, is_called FROM {sequence_name}")
                    last_value, is_called = cursor.fetchone()
                    handle.write(
                        f"SELECT setval('{sequence_name}', {last_value}, "
                        f"{'true' if is_called else 'false'});\n"
                    )

            print(f"tablas: {len(tables)}")
            print(f"secuencias: {len(sequences)}")
            print(f"sql: {args.output}")
            print(f"secuencias_sql: {args.sequences_output}")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
