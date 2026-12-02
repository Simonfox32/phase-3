"""PostgreSQL access. Reads and writes go through separate, guarded paths."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

import psycopg

from config import DATABASE_URL

TABLES = ("airlines", "airports", "airplanes", "routes", "uses_airplane")
MAX_ROWS = 2000


class QueryError(Exception):
    """A query failed in a way the user (or the LLM) can act on."""


@dataclass
class Result:
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)


@dataclass
class Change:
    """A write that has run but is not committed yet."""
    sql: str
    verb: str
    table: str
    count: int
    result: Result
    side_effects: list[str]


def _clean(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _strip(sql: str) -> str:
    return sql.strip().rstrip(";").strip()


class Database:
    def __init__(self, url: str = DATABASE_URL):
        self.url = url
        with self._connect() as conn:
            row = conn.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            self._superuser = bool(row and row[0])

    def _connect(self):
        # Fresh connection per statement: no session state can leak between queries.
        return psycopg.connect(self.url, autocommit=False, connect_timeout=5)

    # ------------------------------------------------------------- reading

    def read(self, sql: str, params: dict | None = None) -> Result:
        """Run one query in a READ ONLY transaction, which is always rolled back."""
        conn = self._connect()
        try:
            conn.read_only = True
            conn.execute("SET LOCAL statement_timeout = '20s'")
            if self._superuser:
                # Drop superuser powers (e.g. reading server files).
                conn.execute("SET LOCAL ROLE pg_read_all_data")
            # prepare=True refuses more than one statement per call.
            cur = conn.execute(sql, params, prepare=True)
            rows = cur.fetchmany(MAX_ROWS)
            columns = [c.name for c in cur.description]
            return Result(columns, [tuple(_clean(v) for v in r) for r in rows])
        except psycopg.Error as e:
            raise QueryError(_message(e)) from e
        finally:
            conn.rollback()
            conn.close()

    def read_untrusted(self, sql: str) -> Result:
        """Run SQL written by the LLM: SELECT only."""
        sql = _strip(sql)
        body = re.sub(r"^(\s|\(|--[^\n]*\n|/\*.*?\*/)+", "", sql, flags=re.S)
        if not re.match(r"(select|with|values|table)\b", body, re.I):
            raise QueryError("Only SELECT queries are allowed here.")
        return self.read(sql)

    # ------------------------------------------------------------- writing

    def write(self, sql: str, confirm) -> Change | None:
        """Run one INSERT/UPDATE/DELETE, show its effect, commit only if confirmed.

        Returns the Change if committed, or None if the user declined.
        """
        sql = _strip(sql)
        m = re.match(
            r"(insert\s+into|update|delete\s+from)\s+(?:only\s+)?(?:public\.)?\"?(\w+)\"?\b",
            sql, re.I,
        )
        if not m:
            raise QueryError("Only a single INSERT, UPDATE or DELETE statement is allowed here.")
        verb, table = m.group(1).split()[0].upper(), m.group(2).lower()
        if table not in TABLES:
            raise QueryError(f"'{table}' is not one of the application's tables.")
        if verb != "INSERT" and not re.search(r"\bwhere\b", sql, re.I):
            raise QueryError(f"{verb} needs a WHERE clause.")
        if re.search(r"\b(pg_\w+|lo_\w+|dblink\w*|set_config)\s*\(", sql, re.I):
            raise QueryError("That function is not allowed in data changes.")
        returning = sql if re.search(r"\breturning\b", sql, re.I) else sql + "\nRETURNING *"

        conn = self._connect()
        try:
            conn.execute("SET LOCAL statement_timeout = '30s'")
            before = _reference_counts(conn)
            with conn.cursor() as cur:
                cur.execute(returning, prepare=True)
                columns = [c.name for c in cur.description]
                rows = [tuple(_clean(v) for v in r) for r in cur.fetchall()]
            effects = _side_effects(before, _reference_counts(conn), table, verb)
            change = Change(sql, verb, table, len(rows), Result(columns, rows), effects)
            if not rows:
                raise QueryError("No rows matched, so nothing was changed.")
            if not confirm(change):
                return None
            conn.commit()
            return change
        except psycopg.Error as e:
            raise QueryError(_message(e)) from e
        finally:
            conn.rollback()
            conn.close()


_LINKS = {
    "airline_id": "will lose their airline",
    "source_airport_id": "will lose their source airport",
    "destination_airport_id": "will lose their destination airport",
}


def _reference_counts(conn) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE airline_id IS NULL),"
        " COUNT(*) FILTER (WHERE source_airport_id IS NULL),"
        " COUNT(*) FILTER (WHERE destination_airport_id IS NULL),"
        " (SELECT COUNT(*) FROM uses_airplane) FROM routes"
    ).fetchone()
    return dict(zip([*_LINKS, "uses_airplane"], row))


def _side_effects(before, after, table, verb) -> list[str]:
    """What the foreign-key rules did besides the requested change."""
    out = []
    if verb != "DELETE":
        return out
    if table in ("airlines", "airports"):
        for col, text in _LINKS.items():
            if (n := after[col] - before[col]) > 0:
                out.append(f"{n} route(s) {text} (the routes stay, {col} becomes NULL)")
    if table in ("routes", "airplanes"):
        if (n := before["uses_airplane"] - after["uses_airplane"]) > 0:
            out.append(f"{n} uses_airplane row(s) will be deleted too (ON DELETE CASCADE)")
    return out


def _message(e: psycopg.Error) -> str:
    diag = e.diag
    if diag and diag.message_primary:
        parts = [diag.message_primary, diag.message_detail, diag.message_hint]
        return ". ".join(p for p in parts if p)
    return str(e).strip() or type(e).__name__
