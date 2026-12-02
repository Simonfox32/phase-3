"""The database tools. Gemini decides which one to call.

Phase 1 tools:   get_database_schema, execute_sql, search_airports, find_routes
Added for the proposal's example questions (1d):
                 find_connections, rank_airports, summarize_destinations
Added for the Phase 2 INSERT/UPDATE/DELETE queries:
                 modify_data
"""
from __future__ import annotations

import re

from db import Database, QueryError, Result

COUNTRY_ALIASES = {
    "usa": "United States", "us": "United States", "u.s.": "United States",
    "america": "United States", "uk": "United Kingdom", "england": "United Kingdom",
    "great britain": "United Kingdom", "uae": "United Arab Emirates",
    "czechia": "Czech Republic", "korea": "South Korea",
}


# --------------------------------------------------------------- SQL pieces

def miles(a: str, b: str) -> str:
    """Great-circle distance in miles between two airport aliases."""
    return (
        f"ROUND((3959 * ACOS(LEAST(1.0, GREATEST(-1.0,\n"
        f"           SIN(RADIANS({a}.latitude)) * SIN(RADIANS({b}.latitude))\n"
        f"         + COS(RADIANS({a}.latitude)) * COS(RADIANS({b}.latitude))\n"
        f"         * COS(RADIANS({b}.longitude - {a}.longitude))))))::numeric)"
    )


def airports_cte(name: str) -> str:
    """CTE pair that turns a place (code, city, country or name) into airport ids.

    Every airport is ranked by how well it matches; only the best rank is kept,
    so 'PHX' means one airport while 'London' means all of London's airports.
    """
    return f"""{name}_matches AS (
    SELECT ap.airport_id,
           DENSE_RANK() OVER (PARTITION BY t.term ORDER BY
               CASE WHEN ap.iata = UPPER(t.term) OR ap.icao = UPPER(t.term) THEN 1
                    WHEN LOWER(ap.city) = LOWER(t.term)                     THEN 2
                    WHEN LOWER(ap.country) = LOWER(t.term)                  THEN 3
                    WHEN LOWER(ap.name) = LOWER(t.term)                     THEN 4
                    WHEN STARTS_WITH(LOWER(ap.city), LOWER(t.term))         THEN 5
                    ELSE 6 END) AS match_rank
    FROM airports ap
    JOIN UNNEST(%({name})s::text[]) AS t(term)
      ON ap.iata = UPPER(t.term) OR ap.icao = UPPER(t.term)
      OR LOWER(ap.country) = LOWER(t.term)
      OR STARTS_WITH(LOWER(ap.city), LOWER(t.term))
      OR STRPOS(LOWER(ap.name), LOWER(t.term)) > 0
),
{name} AS (
    SELECT DISTINCT airport_id FROM {name}_matches WHERE match_rank = 1
)"""


# Only airlines that actually fly something, best match first.
AIRLINE_CTE = """carrier_matches AS (
    SELECT al.airline_id,
           DENSE_RANK() OVER (ORDER BY
               CASE WHEN al.iata = UPPER(%(carrier)s) OR al.icao = UPPER(%(carrier)s) THEN 1
                    WHEN LOWER(al.name) = LOWER(%(carrier)s)                          THEN 2
                    WHEN STARTS_WITH(LOWER(al.name), LOWER(%(carrier)s))              THEN 3
                    ELSE 4 END) AS match_rank
    FROM airlines al
    WHERE EXISTS (SELECT 1 FROM routes r WHERE r.airline_id = al.airline_id)
      AND (al.iata = UPPER(%(carrier)s) OR al.icao = UPPER(%(carrier)s)
           OR STRPOS(LOWER(al.name), LOWER(%(carrier)s)) > 0)
),
carrier AS (
    SELECT airline_id FROM carrier_matches WHERE match_rank = 1
)"""


def place_terms(text: str) -> list[str]:
    """'PHX' -> ['PHX'];  'JFK, LGA' -> ['JFK', 'LGA'];  'usa' -> ['United States']"""
    text = " ".join(text.split())
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) > 1 and all(re.fullmatch(r"[A-Za-z0-9]{3,4}", p) for p in parts):
        return parts
    # 'Paris, France' -> 'Paris'
    if len(parts) > 1:
        text = parts[0]
    return [COUNTRY_ALIASES.get(text.lower(), text)]


# -------------------------------------------------------------------- tools

class Tools:
    def __init__(self, db: Database, confirm=lambda change: False):
        self.db = db
        self.confirm = confirm
        self.wrote = False

    def _require(self, label: str, text: str) -> list[str]:
        terms = place_terms(text or "")
        if not terms[0]:
            raise QueryError(f"Please give a {label}.")
        for term in terms:
            found = self.db.read(
                f"WITH {airports_cte('place')} SELECT 1 FROM place LIMIT 1", {"place": [term]}
            )
            if not found.rows:
                raise QueryError(f"No airport, city or country in the database matches '{term}'.")
        return terms

    def _require_airline(self, text: str) -> str:
        if not self.db.read(f"WITH {AIRLINE_CTE} SELECT 1 FROM carrier LIMIT 1",
                            {"carrier": text}).rows:
            raise QueryError(f"No airline with routes in the database matches '{text}'.")
        return text

    def get_database_schema(self) -> Result:
        return self.db.read("""
SELECT c.relname AS table_name,
       a.attname AS column_name,
       FORMAT_TYPE(a.atttypid, a.atttypmod) AS data_type,
       CASE WHEN pk.conname IS NOT NULL THEN 'PK' ELSE '' END AS primary_key,
       COALESCE(STRING_AGG(fk.confrelid::regclass || '(' || fa.attname || ')', ', '), '')
           AS references
FROM pg_class c
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_constraint pk
       ON pk.conrelid = c.oid AND pk.contype = 'p' AND a.attnum = ANY (pk.conkey)
LEFT JOIN pg_constraint fk
       ON fk.conrelid = c.oid AND fk.contype = 'f' AND a.attnum = ANY (fk.conkey)
LEFT JOIN pg_attribute fa ON fa.attrelid = fk.confrelid AND fa.attnum = fk.confkey[1]
WHERE c.relnamespace = 'public'::regnamespace
  AND c.relname IN ('airlines', 'airports', 'airplanes', 'routes', 'uses_airplane')
GROUP BY c.relname, a.attname, a.attnum, a.atttypid, a.atttypmod, pk.conname
ORDER BY ARRAY_POSITION(ARRAY['airlines','airports','airplanes','routes','uses_airplane'],
                        c.relname::text), a.attnum""".strip())

    def execute_sql(self, query: str) -> Result:
        return self.db.read_untrusted(query)

    def search_airports(self, location: str = "", airport_name: str = "",
                        iata_code: str = "") -> Result:
        location = COUNTRY_ALIASES.get(location.strip().lower(), location.strip())
        params = {"location": location, "airport_name": airport_name.strip(),
                  "iata_code": iata_code.strip()}
        where = []
        if location:
            where.append("""(STARTS_WITH(LOWER(ap.city), LOWER(%(location)s))
       OR LOWER(ap.country) = LOWER(%(location)s)
       OR STRPOS(LOWER(ap.city || ', ' || ap.country), LOWER(%(location)s)) > 0
       OR LOWER(ap.timezone_name) = LOWER(%(location)s))""")
        if params["airport_name"]:
            where.append("STRPOS(LOWER(ap.name), LOWER(%(airport_name)s)) > 0")
        if params["iata_code"]:
            where.append("(ap.iata = UPPER(%(iata_code)s) OR ap.icao = UPPER(%(iata_code)s))")
        if not where:
            raise QueryError("Give a location, an airport name or an IATA code.")
        return self.db.read(f"""WITH traffic AS (
    SELECT r.source_airport_id,
           COUNT(DISTINCT r.destination_airport_id) AS destinations,
           COUNT(DISTINCT r.airline_id)             AS airlines
    FROM routes r
    GROUP BY r.source_airport_id
)
SELECT ap.airport_id, ap.iata, ap.name, ap.city, ap.country,
       COALESCE(t.destinations, 0) AS destinations,
       COALESCE(t.airlines, 0)     AS airlines,
       ap.icao,
       ROUND(ap.latitude::numeric, 4)  AS latitude,
       ROUND(ap.longitude::numeric, 4) AS longitude
FROM airports ap
LEFT JOIN traffic t ON t.source_airport_id = ap.airport_id
WHERE {' AND '.join(where)}
ORDER BY destinations DESC, ap.name
LIMIT 200""", params)

    def find_routes(self, origin: str = "", destination: str = "", airline: str = "") -> Result:
        if not (origin or destination or airline):
            raise QueryError("Give an origin, a destination, an airline, or a combination.")
        ctes, where, params = [], [], {}
        if origin:
            params["origin"] = self._require("origin", origin)
            ctes.append(airports_cte("origin"))
            where.append("r.source_airport_id IN (SELECT airport_id FROM origin)")
        if destination:
            params["destination"] = self._require("destination", destination)
            ctes.append(airports_cte("destination"))
            where.append("r.destination_airport_id IN (SELECT airport_id FROM destination)")
        if airline:
            params["carrier"] = self._require_airline(airline)
            ctes.append(AIRLINE_CTE)
            where.append("r.airline_id IN (SELECT airline_id FROM carrier)")
        return self.db.read("WITH " + ",\n".join(ctes) + f"""
SELECT src.iata AS "from", dst.iata AS "to",
       dst.city AS destination, dst.country,
       COALESCE(al.name, r.airline_code) AS airline,
       r.stops,
       {miles('src', 'dst')} AS miles,
       STRING_AGG(DISTINCT ua.airplane_name, ', ' ORDER BY ua.airplane_name) AS aircraft
FROM routes r
JOIN airports src ON src.airport_id = r.source_airport_id
JOIN airports dst ON dst.airport_id = r.destination_airport_id
LEFT JOIN airlines al      ON al.airline_id = r.airline_id
LEFT JOIN uses_airplane ua ON ua.route_id = r.route_id
WHERE {' AND '.join(where)}
GROUP BY r.route_id, src.airport_id, dst.airport_id, al.airline_id
ORDER BY src.iata, dst.country, dst.city, airline""", params)

    def find_connections(self, origin: str, destination: str, airline: str = "",
                         max_stops: int = 4) -> Result:
        """Itineraries with the fewest flights, shortest distance first."""
        params = {"origin": self._require("origin", origin),
                  "destination": self._require("destination", destination),
                  "max_flights": max(0, min(int(max_stops), 5)) + 1}
        carrier_cte = only_legs = only_names = only_all = ""
        if airline:
            params["carrier"] = self._require_airline(airline)
            in_carrier = "r.airline_id IN (SELECT airline_id FROM carrier)"
            carrier_cte = AIRLINE_CTE + ",\n"
            only_legs = f"\n    WHERE {in_carrier}"
            only_names = f"\n          WHERE {in_carrier}"
            only_all = f"\n        WHERE {in_carrier}"
        return self.db.read(f"""WITH RECURSIVE
{airports_cte('origin')},
{airports_cte('destination')},
{carrier_cte}legs AS MATERIALIZED (
    SELECT r.source_airport_id AS src, r.destination_airport_id AS dst,
           MIN(r.stops) AS stops,
           {miles('s', 'd')} AS miles
    FROM routes r
    JOIN airports s ON s.airport_id = r.source_airport_id
    JOIN airports d ON d.airport_id = r.destination_airport_id{only_legs}
    GROUP BY r.source_airport_id, r.destination_airport_id, s.airport_id, d.airport_id
),
-- walk backwards from the destination: how many flights away is each airport?
backwards AS (
    SELECT airport_id, 0 AS flights_left FROM destination
    UNION
    SELECT l.src, b.flights_left + 1
    FROM backwards b
    JOIN legs l ON l.dst = b.airport_id
    WHERE b.flights_left < %(max_flights)s
),
distance AS MATERIALIZED (
    SELECT airport_id, MIN(flights_left) AS flights_left
    FROM backwards GROUP BY airport_id
),
-- walk forwards from the origin, only taking flights that get closer
trips AS (
    SELECT d.airport_id AS here, d.flights_left, ARRAY[d.airport_id] AS path,
           0 AS extra_stops, 0::numeric AS miles
    FROM distance d
    WHERE d.airport_id IN (SELECT airport_id FROM origin)
      AND d.flights_left = (SELECT MIN(flights_left) FROM distance
                            WHERE airport_id IN (SELECT airport_id FROM origin))
    UNION ALL
    SELECT l.dst, d.flights_left, t.path || l.dst,
           t.extra_stops + l.stops, t.miles + l.miles
    FROM trips t
    JOIN legs l     ON l.src = t.here
    JOIN distance d ON d.airport_id = l.dst AND d.flights_left = t.flights_left - 1
),
best AS (
    SELECT path, CARDINALITY(path) - 1 AS flights,
           CARDINALITY(path) - 2 + extra_stops AS stops, miles
    FROM trips
    WHERE flights_left = 0 AND CARDINALITY(path) > 1
    ORDER BY stops, miles
    LIMIT 12
)
SELECT itinerary.codes AS itinerary, b.stops, b.miles,
       same_airline.names AS one_airline_all_the_way,
       carriers.per_flight AS airlines_per_flight
FROM best b
CROSS JOIN LATERAL (
    SELECT STRING_AGG(COALESCE(ap.iata, ap.icao), ' → ' ORDER BY p.n) AS codes
    FROM UNNEST(b.path) WITH ORDINALITY AS p(airport_id, n)
    JOIN airports ap USING (airport_id)
) itinerary
LEFT JOIN LATERAL (
    -- airlines that fly EVERY leg of this itinerary (relational division)
    SELECT STRING_AGG(al.name, ', ' ORDER BY al.name) AS names
    FROM airlines al
    WHERE al.airline_id IN (
        SELECT r.airline_id
        FROM GENERATE_SUBSCRIPTS(b.path, 1) AS i
        JOIN routes r ON r.source_airport_id = b.path[i]
                     AND r.destination_airport_id = b.path[i + 1]{only_all}
        GROUP BY r.airline_id
        HAVING COUNT(DISTINCT i) = b.flights)
) same_airline ON TRUE
LEFT JOIN LATERAL (
    SELECT STRING_AGG(leg.names, ' | ' ORDER BY leg.i) AS per_flight
    FROM (SELECT i, STRING_AGG(DISTINCT COALESCE(al.name, r.airline_code), ', ') AS names
          FROM GENERATE_SUBSCRIPTS(b.path, 1) AS i
          JOIN routes r ON r.source_airport_id = b.path[i]
                       AND r.destination_airport_id = b.path[i + 1]
          LEFT JOIN airlines al ON al.airline_id = r.airline_id{only_names}
          GROUP BY i) leg
) carriers ON TRUE
ORDER BY b.stops, b.miles""", params)

    def rank_airports(self, location: str) -> Result:
        params = {"place": self._require("location", location)}
        return self.db.read(f"""WITH {airports_cte('place')},
service AS (
    SELECT r.source_airport_id AS airport_id,
           COUNT(DISTINCT COALESCE(r.airline_id::text, r.airline_code)) AS airlines,
           COUNT(DISTINCT r.destination_airport_id) AS destinations,
           COUNT(DISTINCT d.country)                AS countries
    FROM routes r
    LEFT JOIN airports d ON d.airport_id = r.destination_airport_id
    WHERE r.source_airport_id IN (SELECT airport_id FROM place)
    GROUP BY r.source_airport_id
),
top_airline AS (
    SELECT * FROM (
        SELECT r.source_airport_id AS airport_id, al.name,
               ROW_NUMBER() OVER (PARTITION BY r.source_airport_id
                                  ORDER BY COUNT(*) DESC, al.name) AS n
        FROM routes r
        JOIN airlines al ON al.airline_id = r.airline_id
        WHERE r.source_airport_id IN (SELECT airport_id FROM place)
        GROUP BY r.source_airport_id, al.airline_id) ranked
    WHERE n = 1
)
SELECT RANK() OVER (ORDER BY s.airlines DESC, s.destinations DESC) AS rank,
       ap.iata, ap.name AS airport, ap.city, ap.country,
       s.airlines, s.destinations, s.countries, t.name AS biggest_airline
FROM service s
JOIN airports ap USING (airport_id)
LEFT JOIN top_airline t USING (airport_id)
ORDER BY rank, ap.name""", params)

    def summarize_destinations(self, origin: str) -> Result:
        params = {"origin": self._require("origin", origin)}
        return self.db.read(f"""WITH {airports_cte('origin')},
nonstop AS (
    SELECT d.country, d.airport_id, d.city, al.airline_id, al.name AS airline
    FROM routes r
    JOIN airports d       ON d.airport_id = r.destination_airport_id
    LEFT JOIN airlines al ON al.airline_id = r.airline_id
    WHERE r.source_airport_id IN (SELECT airport_id FROM origin) AND r.stops = 0
),
totals AS (
    SELECT GROUPING(country) AS is_total, country,
           COUNT(DISTINCT airport_id) AS airports,
           COUNT(DISTINCT airline_id) AS airlines
    FROM nonstop
    GROUP BY ROLLUP (country)
),
leaders AS (
    SELECT is_total, country, airline, served FROM (
        SELECT GROUPING(country) AS is_total, country, airline,
               COUNT(DISTINCT airport_id) AS served,
               ROW_NUMBER() OVER (PARTITION BY GROUPING(country), country
                                  ORDER BY COUNT(DISTINCT airport_id) DESC, airline) AS n
        FROM nonstop
        WHERE airline IS NOT NULL
        GROUP BY GROUPING SETS ((country, airline), (airline))) ranked
    WHERE n = 1
)
SELECT CASE t.is_total WHEN 1 THEN 'ALL COUNTRIES' ELSE t.country END AS country,
       t.airports AS destinations, t.airlines,
       l.airline AS top_airline, l.served AS top_airline_destinations
FROM totals t
LEFT JOIN leaders l
       ON l.is_total = t.is_total AND l.country IS NOT DISTINCT FROM t.country
WHERE t.airports > 0
ORDER BY t.is_total DESC, t.airports DESC, t.country""", params)

    def modify_data(self, statement: str) -> Result:
        change = self.db.write(statement, self.confirm)
        if change is None:
            raise QueryError("Change declined, nothing was saved.")
        self.wrote = True
        return change.result


# ------------------------------------------------- descriptions for the LLM

def _tool(name, description, required=(), **props):
    return {
        "name": name,
        "description": description,
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                k: {"type": "integer" if k == "max_stops" else "string", "description": v}
                for k, v in props.items()
            },
            "required": list(required),
        },
    }


_PLACE = "IATA/ICAO code (preferred), several codes separated by commas, a city, or a country"

DECLARATIONS = [
    _tool("get_database_schema",
          "Tables, columns, data types, primary and foreign keys. Call before execute_sql "
          "or modify_data if you have not seen the schema yet."),
    _tool("execute_sql",
          "Run one read-only PostgreSQL SELECT (CTEs, window functions, recursion, set "
          "operations allowed). Use for questions the other tools do not answer directly.",
          ["query"], query="A single SELECT statement"),
    _tool("search_airports",
          "Find airports by place, name or code, with how many destinations and airlines each has.",
          location="City, country, or IANA timezone name. US states are not stored; Arizona "
                   "can be searched as America/Phoenix",
          airport_name="Part of the airport's name", iata_code="IATA or ICAO code"),
    _tool("find_routes",
          "Direct routes filtered by any mix of origin, destination and airline, with the "
          "aircraft used. Answers 'which airlines fly A to B' and 'does airline X fly to B'.",
          origin=_PLACE, destination=_PLACE, airline="Airline name or code"),
    _tool("find_connections",
          "Itineraries with the fewest stops between two places, shortest distance first, "
          "including airlines per flight and any airline that flies the whole trip.",
          ["origin", "destination"],
          origin=_PLACE, destination=_PLACE, airline="Only use this airline",
          max_stops="0 to 5, default 4"),
    _tool("rank_airports",
          "Rank the airports in a place by how many airlines serve them. Answers 'which "
          "airport has the most airline options in/for X'.",
          ["location"], location=_PLACE),
    _tool("summarize_destinations",
          "Everywhere reachable nonstop from a place: total and per-country destination "
          "counts and the top airline for each.",
          ["origin"], origin=_PLACE),
    _tool("modify_data",
          "Propose one INSERT, UPDATE or DELETE. The app shows the user the effect and asks "
          "them to confirm before committing. Use only when the user asks to change data.",
          ["statement"], statement="A single INSERT, UPDATE or DELETE statement"),
]
