PRAGMA foreign_keys = ON;

-- Three business tables and one import/provenance table. All timestamps UTC ISO-8601.
CREATE TABLE IF NOT EXISTS roads (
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
CREATE INDEX IF NOT EXISTS idx_roads_name ON roads(name, direction);

CREATE TABLE IF NOT EXISTS source_snapshots (
    snapshot_id INTEGER PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    content_sha256 TEXT NOT NULL,
    queried_at TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    region TEXT NOT NULL,
    rectangle TEXT,
    api_status TEXT,
    api_info TEXT,
    api_infocode TEXT,
    traffic_description TEXT,
    evaluation_json TEXT NOT NULL,
    road_count INTEGER NOT NULL,
    raw_gzip BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_region_time ON source_snapshots(region, queried_at DESC);

CREATE TABLE IF NOT EXISTS observations (
    snapshot_id INTEGER NOT NULL REFERENCES source_snapshots(snapshot_id),
    source_row INTEGER NOT NULL,
    road_id TEXT NOT NULL REFERENCES roads(road_id),
    queried_at TEXT NOT NULL,
    speed_kmh REAL CHECK(speed_kmh IS NULL OR speed_kmh >= 0),
    source_status TEXT,
    angle REAL,
    quality TEXT NOT NULL CHECK(quality IN ('present', 'missing_speed', 'invalid_speed')),
    PRIMARY KEY(snapshot_id, source_row)
);
CREATE INDEX IF NOT EXISTS idx_observations_road_time ON observations(road_id, queried_at DESC, snapshot_id DESC, source_row DESC);
CREATE INDEX IF NOT EXISTS idx_observations_time ON observations(queried_at);

-- Exactly six rows per road after publication through replace_forecast(). No synthetic forecasts.
CREATE TABLE IF NOT EXISTS latest_forecasts (
    road_id TEXT NOT NULL REFERENCES roads(road_id),
    step INTEGER NOT NULL CHECK(step BETWEEN 1 AND 6),
    horizon_minutes INTEGER NOT NULL CHECK(horizon_minutes = step * 5),
    issued_at TEXT NOT NULL,
    data_cutoff_at TEXT NOT NULL,
    target_at TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    model_version TEXT NOT NULL,
    speed_kmh REAL NOT NULL CHECK(speed_kmh >= 0),
    lower_kmh REAL CHECK(lower_kmh IS NULL OR (lower_kmh >= 0 AND lower_kmh <= speed_kmh)),
    upper_kmh REAL CHECK(upper_kmh IS NULL OR upper_kmh >= speed_kmh),
    PRIMARY KEY(road_id, step),
    CHECK((lower_kmh IS NULL) = (upper_kmh IS NULL))
);

CREATE VIEW IF NOT EXISTS latest_observations AS
SELECT * FROM (
    SELECT o.*, ROW_NUMBER() OVER (
        PARTITION BY road_id ORDER BY queried_at DESC, snapshot_id DESC, source_row DESC
    ) AS recency_rank
    FROM observations o
) WHERE recency_rank = 1;

CREATE TABLE IF NOT EXISTS road_identities (
    namespace TEXT NOT NULL,
    external_id TEXT NOT NULL,
    road_id TEXT NOT NULL REFERENCES roads(road_id),
    evidence TEXT NOT NULL,
    reviewed_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(namespace,external_id)
);
CREATE INDEX IF NOT EXISTS idx_identities_road ON road_identities(road_id);
CREATE TRIGGER IF NOT EXISTS identity_no_update BEFORE UPDATE ON road_identities
BEGIN SELECT RAISE(ABORT,'identity mappings are immutable'); END;
CREATE TRIGGER IF NOT EXISTS identity_no_delete BEFORE DELETE ON road_identities
BEGIN SELECT RAISE(ABORT,'identity mappings are immutable'); END;
CREATE TRIGGER IF NOT EXISTS road_id_immutable BEFORE UPDATE OF road_id ON roads
WHEN NEW.road_id != OLD.road_id
BEGIN SELECT RAISE(ABORT,'canonical road_id is immutable'); END;
PRAGMA user_version = 2;
