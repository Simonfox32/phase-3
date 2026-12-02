-- The complex SELECT queries behind the application.
-- Every query runs as is:  psql -d flights -f sql/complex_queries.sql

-- name: Airlines with the most international routes from Phoenix
-- uses: 3 joins, join condition on two airports, GROUP BY, HAVING, STRING_AGG
SELECT al.name AS airline,
       COUNT(DISTINCT dst.airport_id) AS international_destinations,
       COUNT(DISTINCT dst.country)    AS countries,
       STRING_AGG(DISTINCT dst.country, ', ' ORDER BY dst.country) AS country_list
FROM routes r
JOIN airlines al  ON al.airline_id  = r.airline_id
JOIN airports src ON src.airport_id = r.source_airport_id
JOIN airports dst ON dst.airport_id = r.destination_airport_id
                 AND dst.country <> src.country
WHERE src.iata = 'PHX'
GROUP BY al.airline_id, al.name
HAVING COUNT(DISTINCT dst.airport_id) >= 2
ORDER BY international_destinations DESC, countries DESC, airline;

-- name: Countries reachable nonstop from Phoenix and the airline serving the most cities in each
-- uses: CTE, 3 joins, GROUP BY, window function (RANK)
WITH per_airline AS (
    SELECT dst.country, al.name AS airline,
           COUNT(DISTINCT dst.airport_id) AS destinations,
           RANK() OVER (PARTITION BY dst.country
                        ORDER BY COUNT(DISTINCT dst.airport_id) DESC) AS place
    FROM routes r
    JOIN airports src ON src.airport_id = r.source_airport_id
    JOIN airports dst ON dst.airport_id = r.destination_airport_id
    JOIN airlines al  ON al.airline_id  = r.airline_id
    WHERE src.iata = 'PHX' AND r.stops = 0
    GROUP BY dst.country, al.airline_id, al.name
)
SELECT country, STRING_AGG(airline, ', ' ORDER BY airline) AS leading_airline, destinations
FROM per_airline
WHERE place = 1
GROUP BY country, destinations
ORDER BY destinations DESC, country;

-- name: Fewest flights from Phoenix to ten major airports around the world
-- uses: recursive CTE (breadth-first search), UNION deduplication, aggregate, join
WITH RECURSIVE reach AS (
    SELECT airport_id, 0 AS flights FROM airports WHERE iata = 'PHX'
    UNION
    SELECT r.destination_airport_id, reach.flights + 1
    FROM reach
    JOIN routes r ON r.source_airport_id = reach.airport_id
    WHERE reach.flights < 4 AND r.destination_airport_id IS NOT NULL
),
nearest AS (
    SELECT airport_id, MIN(flights) AS flights FROM reach GROUP BY airport_id
)
SELECT ap.iata, ap.city, ap.country, n.flights AS flights_needed, n.flights - 1 AS stops
FROM nearest n
JOIN airports ap USING (airport_id)
WHERE ap.iata IN ('LHR', 'NRT', 'SIN', 'SYD', 'JNB', 'GRU', 'DXB', 'CDG', 'AKL', 'CPT')
ORDER BY flights_needed, ap.iata;

-- name: Airlines that fly from Phoenix to ALL of Los Angeles, Denver, Chicago and Dallas
-- uses: relational division (double NOT EXISTS), correlated subqueries
SELECT al.name AS airline, al.iata, al.country
FROM airlines al
WHERE EXISTS (SELECT 1 FROM routes r WHERE r.airline_id = al.airline_id)
  AND NOT EXISTS (
        SELECT 1
        FROM airports wanted
        WHERE wanted.iata IN ('LAX', 'DEN', 'ORD', 'DFW')
          AND NOT EXISTS (
                SELECT 1
                FROM routes r
                JOIN airports src ON src.airport_id = r.source_airport_id
                WHERE src.iata = 'PHX'
                  AND r.airline_id = al.airline_id
                  AND r.destination_airport_id = wanted.airport_id))
ORDER BY al.name;

-- name: Places you can fly nonstop from Phoenix but not from Los Angeles
-- uses: set difference (EXCEPT), CTE, joins, GROUP BY
WITH only_phx AS (
    SELECT r.destination_airport_id AS airport_id
    FROM routes r JOIN airports s ON s.airport_id = r.source_airport_id
    WHERE s.iata = 'PHX' AND r.stops = 0
    EXCEPT
    SELECT r.destination_airport_id
    FROM routes r JOIN airports s ON s.airport_id = r.source_airport_id
    WHERE s.iata = 'LAX' AND r.stops = 0
)
SELECT ap.iata, ap.city, ap.country,
       COUNT(DISTINCT r.airline_id) AS airlines,
       STRING_AGG(DISTINCT al.name, ', ' ORDER BY al.name) AS operated_by
FROM only_phx o
JOIN airports ap  ON ap.airport_id = o.airport_id
JOIN routes r     ON r.destination_airport_id = o.airport_id
JOIN airports src ON src.airport_id = r.source_airport_id AND src.iata = 'PHX'
LEFT JOIN airlines al ON al.airline_id = r.airline_id
WHERE ap.iata <> 'LAX'
GROUP BY ap.airport_id, ap.iata, ap.city, ap.country
ORDER BY airlines DESC, ap.city;

-- name: Airlines with a fleet at least twice as varied as average
-- uses: 3 joins through uses_airplane, GROUP BY, HAVING against a nested aggregate subquery
SELECT al.name AS airline, al.country,
       COUNT(DISTINCT ua.airplane_name) AS airplane_models,
       COUNT(DISTINCT r.route_id)       AS routes
FROM airlines al
JOIN routes r         ON r.airline_id = al.airline_id
JOIN uses_airplane ua ON ua.route_id  = r.route_id
GROUP BY al.airline_id, al.name, al.country
HAVING COUNT(DISTINCT ua.airplane_name) >= (
    SELECT 2 * AVG(models)
    FROM (SELECT COUNT(DISTINCT u.airplane_name) AS models
          FROM routes r2 JOIN uses_airplane u ON u.route_id = r2.route_id
          WHERE r2.airline_id IS NOT NULL
          GROUP BY r2.airline_id) fleet)
ORDER BY airplane_models DESC, routes DESC
LIMIT 15;

-- name: Longest nonstop flights in the world and the aircraft that fly them
-- uses: 5-table join, great-circle distance, GROUP BY, STRING_AGG
SELECT src.iata || ' → ' || dst.iata AS route, src.city AS "from", dst.city AS "to",
       ROUND((3959 * ACOS(LEAST(1.0,
           SIN(RADIANS(src.latitude)) * SIN(RADIANS(dst.latitude))
         + COS(RADIANS(src.latitude)) * COS(RADIANS(dst.latitude))
         * COS(RADIANS(dst.longitude - src.longitude)))))::numeric) AS miles,
       STRING_AGG(DISTINCT al.name, ', ') AS airlines,
       STRING_AGG(DISTINCT ua.airplane_name, ', ') AS aircraft
FROM routes r
JOIN airports src     ON src.airport_id = r.source_airport_id
JOIN airports dst     ON dst.airport_id = r.destination_airport_id
JOIN airlines al      ON al.airline_id  = r.airline_id
JOIN uses_airplane ua ON ua.route_id    = r.route_id
WHERE r.stops = 0
  AND src.iata IS NOT NULL AND dst.iata IS NOT NULL
GROUP BY src.airport_id, dst.airport_id
ORDER BY miles DESC
LIMIT 15;

-- name: Destinations where Phoenix travelers have only one airline to choose from
-- uses: CTE, GROUP BY / HAVING, window function over an aggregate
WITH single AS (
    SELECT r.destination_airport_id, MIN(r.airline_id) AS airline_id
    FROM routes r
    JOIN airports src ON src.airport_id = r.source_airport_id AND src.iata = 'PHX'
    WHERE r.airline_id IS NOT NULL
    GROUP BY r.destination_airport_id
    HAVING COUNT(DISTINCT r.airline_id) = 1
)
SELECT al.name AS only_airline, dst.iata, dst.city, dst.country,
       COUNT(*) OVER (PARTITION BY al.airline_id) AS cities_only_this_airline_serves
FROM single s
JOIN airports dst ON dst.airport_id = s.destination_airport_id
JOIN airlines al  ON al.airline_id  = s.airline_id
ORDER BY cities_only_this_airline_serves DESC, only_airline, dst.city;

-- name: Best-connected airport in each country
-- uses: chained CTEs, GROUP BY, window functions (ROW_NUMBER and share of total)
WITH service AS (
    SELECT ap.country, ap.iata, ap.name,
           COUNT(DISTINCT r.airline_id)             AS airlines,
           COUNT(DISTINCT r.destination_airport_id) AS destinations,
           COUNT(*)                                 AS routes
    FROM airports ap
    JOIN routes r ON r.source_airport_id = ap.airport_id
    GROUP BY ap.airport_id, ap.country, ap.iata, ap.name
),
ranked AS (
    SELECT service.*,
           ROW_NUMBER() OVER (PARTITION BY country
                              ORDER BY airlines DESC, destinations DESC) AS place,
           ROUND(100.0 * routes / SUM(routes) OVER (PARTITION BY country), 1) AS pct_of_country
    FROM service
)
SELECT country, iata, name AS airport, airlines, destinations, pct_of_country
FROM ranked
WHERE place = 1
ORDER BY airlines DESC, country
LIMIT 25;

-- name: Busiest airports: domestic versus international destinations
-- uses: 2 self-joins on airports, conditional aggregation (FILTER), HAVING
SELECT src.iata, src.city, src.country,
       COUNT(DISTINCT dst.airport_id) FILTER (WHERE dst.country =  src.country) AS domestic,
       COUNT(DISTINCT dst.airport_id) FILTER (WHERE dst.country <> src.country) AS international,
       ROUND(100.0 * COUNT(DISTINCT dst.airport_id) FILTER (WHERE dst.country <> src.country)
             / COUNT(DISTINCT dst.airport_id), 1) AS pct_international
FROM routes r
JOIN airports src ON src.airport_id = r.source_airport_id
JOIN airports dst ON dst.airport_id = r.destination_airport_id
GROUP BY src.airport_id, src.iata, src.city, src.country
HAVING COUNT(DISTINCT dst.airport_id) > 100
ORDER BY COUNT(DISTINCT dst.airport_id) DESC
LIMIT 25;
