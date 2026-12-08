"""Replaceable data sources. Models never depend on CSV/SQL specifics."""
from __future__ import annotations

from typing import Protocol
from pathlib import Path
from datetime import timezone
import pandas as pd
from sqlalchemy import (MetaData, Table, Column, String, Float, DateTime,
                        UniqueConstraint, create_engine, select, insert)

from .data import normalize, parse_time


class ObservationRepository(Protocol):
    def history(self, road_name: str, direction: str, start, end) -> pd.DataFrame: ...


class CSVRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._stamp = None
        self._frame = None

    def history(self, road_name: str, direction: str, start, end) -> pd.DataFrame:
        # Re-read on changes so a collector can replace the CSV without restarting API.
        stamp = (self.path.stat().st_mtime_ns, self.path.stat().st_size)
        if stamp != self._stamp:
            self._frame = normalize(pd.read_csv(self.path, encoding="utf-8-sig"))
            self._stamp = stamp
        f = self._frame
        return f[(f.road_name == road_name) & (f.direction == direction)
                 & (f.timestamp >= parse_time(start)) & (f.timestamp <= parse_time(end))].copy()


metadata = MetaData()
observations = Table(
    "traffic_observations", metadata,
    Column("road_name", String(200), nullable=False),
    Column("direction", String(500), nullable=False),
    Column("timestamp", DateTime(timezone=True), nullable=False),
    Column("speed_kmh", Float, nullable=True),
    UniqueConstraint("road_name", "direction", "timestamp", name="uq_traffic_observation"),
)


class SQLRepository:
    """UTC timestamps in standard table. PostgreSQL/MySQL/SQLite via SQLAlchemy.

    For an existing schema implement ObservationRepository or expose a standard view.
    Construction never creates tables, writes data, or deletes historical records.
    """
    def __init__(self, database_url: str):
        self.engine = create_engine(database_url, pool_pre_ping=True)

    def history(self, road_name: str, direction: str, start, end) -> pd.DataFrame:
        query = (select(observations)
                 .where(observations.c.road_name == road_name,
                        observations.c.direction == direction,
                        observations.c.timestamp >= parse_time(start).tz_convert("UTC").to_pydatetime(),
                        observations.c.timestamp <= parse_time(end).tz_convert("UTC").to_pydatetime())
                 .order_by(observations.c.timestamp))
        with self.engine.connect() as conn:
            records = [dict(r) for r in conn.execute(query).mappings()]
        # SQLite does not preserve timezone info on DateTime round-trips; contract is UTC.
        for r in records:
            if r["timestamp"].tzinfo is None:
                r["timestamp"] = r["timestamp"].replace(tzinfo=timezone.utc)
        return normalize(pd.DataFrame(records, columns=["road_name", "direction", "timestamp", "speed_kmh"]))

    def initialize_schema(self):
        """Explicit provisioning only; API never invokes this automatically."""
        metadata.create_all(self.engine)

    def append_new(self, frame: pd.DataFrame) -> int:
        """Collector integration example. Existing rows are retained unchanged.

        For high-volume/concurrent ingestion use a dialect-specific transactional upsert.
        """
        f = normalize(frame).drop_duplicates(["road_name", "direction", "timestamp"], keep="last")
        rows = f.to_dict("records")
        if not rows:
            return 0
        for row in rows:
            row["timestamp"] = row["timestamp"].tz_convert("UTC").to_pydatetime()
            if pd.isna(row["speed_kmh"]):
                row["speed_kmh"] = None
        dialect = self.engine.dialect.name
        if dialect in ("sqlite", "postgresql"):
            if dialect == "sqlite":
                from sqlalchemy.dialects.sqlite import insert as dialect_insert
            else:
                from sqlalchemy.dialects.postgresql import insert as dialect_insert
            statement = dialect_insert(observations).on_conflict_do_nothing(
                index_elements=["road_name", "direction", "timestamp"])
            with self.engine.begin() as conn:
                result = conn.execute(statement, rows)
                return result.rowcount
        # Retain the portable fallback for other supported SQLAlchemy dialects.
        added = 0
        with self.engine.begin() as conn:
            for row in rows:
                exists = select(observations.c.timestamp).where(
                    observations.c.road_name == row["road_name"], observations.c.direction == row["direction"],
                    observations.c.timestamp == row["timestamp"])
                if conn.execute(exists).first() is None:
                    conn.execute(insert(observations), row)
                    added += 1
        return added

    def close(self):
        self.engine.dispose()
