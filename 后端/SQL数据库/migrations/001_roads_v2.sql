-- Frozen v1 -> v2 parent-table shape. Execute inside the caller's transaction.
CREATE TABLE roads_v2 (
    road_id TEXT PRIMARY KEY,
    region TEXT NOT NULL,
    name TEXT NOT NULL,
    direction TEXT,
    lcodes TEXT,
    polyline TEXT,
    coordinate_system TEXT NOT NULL DEFAULT 'unverified',
    registered_at TEXT NOT NULL,
    first_seen_at TEXT,
    last_seen_at TEXT
);
