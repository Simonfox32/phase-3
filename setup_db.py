"""Create the database, the tables and load the data.

    python setup_db.py            first-time setup
    python setup_db.py --reset    throw away all changes and reload
"""
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from config import DATABASE_URL

HERE = Path(__file__).resolve().parent
TABLES = ["airlines", "airports", "airplanes", "routes", "uses_airplane"]  # parents first


def setup(url: str = DATABASE_URL, reset: bool = False, log=print) -> bool:
    info = conninfo_to_dict(url)
    name = info.get("dbname", "flights")
    try:
        conn = psycopg.connect(url, connect_timeout=5)
    except psycopg.OperationalError as e:
        if "does not exist" not in str(e) or f'database "{name}"' not in str(e):
            raise
        admin = make_conninfo(**{**info, "dbname": "postgres"})
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        log(f"Created database '{name}'.")
        conn = psycopg.connect(url)

    with conn:  # one transaction: either everything loads or nothing changes
        exists = conn.execute("SELECT to_regclass('public.routes')").fetchone()[0]
        if exists and not reset:
            log(f"'{name}' already has the tables. Nothing to do (use --reset to reload them).")
            return False
        conn.execute((HERE / "sql" / "schema.sql").read_text(encoding="utf-8"))
        for table in TABLES:
            with conn.cursor() as cur, open(HERE / "data" / f"{table}.csv", "rb") as f:
                with cur.copy(f"COPY {table} FROM STDIN (FORMAT csv, HEADER true, ENCODING 'UTF8')") as copy:
                    while chunk := f.read(1 << 16):
                        copy.write(chunk)
                log(f"  {table:<14} {conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:>6} rows")
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("ANALYZE")
    log("Done.")
    return True


if __name__ == "__main__":
    reset = "--reset" in sys.argv
    if reset:
        name = conninfo_to_dict(DATABASE_URL).get("dbname", "flights")
        if input(f"Erase and reload every table in '{name}'? Type yes: ").strip().lower() != "yes":
            sys.exit("Cancelled.")
    try:
        setup(reset=reset)
    except psycopg.OperationalError as e:
        sys.exit(f"Cannot connect to PostgreSQL. Is it running, and is DATABASE_URL in .env right?\n\n{e}")
