-- Kevin's DDL from Part 1
DROP TABLE IF EXISTS uses_airplane, routes, airplanes, airports, airlines CASCADE;

CREATE TABLE airlines (
    airline_id  INTEGER,
    name        VARCHAR(100),
    alias       VARCHAR(50),
    iata        VARCHAR(3),
    icao        VARCHAR(4),
    callsign    VARCHAR(50),
    country     VARCHAR(50),
    active      BOOLEAN,              -- source uses Y / N
    PRIMARY KEY (airline_id)
);

CREATE TABLE airports (
    airport_id    INTEGER,
    name          VARCHAR(100),
    city          VARCHAR(50),
    country       VARCHAR(50),
    iata          VARCHAR(3),
    icao          VARCHAR(4),
    latitude      DOUBLE PRECISION,
    longitude     DOUBLE PRECISION,
    altitude      INTEGER,            -- feet
    timezone      NUMERIC(4,2),       -- UTC offset in hours, e.g. 5.75
    dst           CHAR(1),
    timezone_name VARCHAR(50),
    PRIMARY KEY (airport_id)
);

CREATE TABLE airplanes (
    name      VARCHAR(100),
    iata_code VARCHAR(3),
    icao_code VARCHAR(4),
    PRIMARY KEY (name)
);

CREATE TABLE routes (
    route_id                 INTEGER,
    airline_code             VARCHAR(3),
    airline_id               INTEGER,
    source_airport_code      VARCHAR(4),
    source_airport_id        INTEGER,
    destination_airport_code VARCHAR(4),
    destination_airport_id   INTEGER,
    stops                    INTEGER,
    PRIMARY KEY (route_id),
    FOREIGN KEY (airline_id)             REFERENCES airlines (airline_id) ON DELETE SET NULL,
    FOREIGN KEY (source_airport_id)      REFERENCES airports (airport_id) ON DELETE SET NULL,
    FOREIGN KEY (destination_airport_id) REFERENCES airports (airport_id) ON DELETE SET NULL
);

-- many-to-many between routes and airplanes
CREATE TABLE uses_airplane (
    route_id      INTEGER,
    airplane_name VARCHAR(100),
    PRIMARY KEY (route_id, airplane_name),
    FOREIGN KEY (route_id)      REFERENCES routes (route_id)      ON DELETE CASCADE,
    FOREIGN KEY (airplane_name) REFERENCES airplanes (name)       ON DELETE CASCADE
);
