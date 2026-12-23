"""Read-only per-segment display selection. No writes to either forecast table."""
import csv
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from threading import Lock

UTC = timezone.utc


def latest_window(rows, window, cutoff):
    """Newest measured endpoint with enough causal history, newest row wins per slot.

    Rows arrive newest first. A measured slot can seed at most two missing slots.
    Do not join separate data sources, or bridge a larger gap.
    """
    values = {}
    previous = end = oldest = None
    found = False
    for at, speed in rows:
        if at > cutoff:
            continue
        tick = int(at.timestamp() // 300)
        if tick == previous:
            continue
        previous = tick
        if found and tick < end - 12:
            break
        if speed is None or not 0 <= speed <= 180:
            continue
        if not found and (oldest is None or oldest - tick > 3):
            values.clear()
            end = tick
        values[tick] = (at, speed)
        oldest = tick
        if end - tick >= window - 1:
            found = True
            if end - tick >= 12:
                break
    return tuple(reversed(values.values())) if found else ()


class Display:
    def __init__(self, driver):
        self.driver = driver
        self.archive = driver.root / 'traffic_training_data' / 'traffic_observations.csv'
        self.lock = Lock()
        self.signature = None
        self.index = {}
        self.predict = lru_cache(maxsize=256)(self._predict)

    def archive_rows(self, road):
        try:
            stat = self.archive.stat()
        except FileNotFoundError:
            return ()
        with self.lock:
            signature = (stat.st_mtime_ns, stat.st_size)
            if signature != self.signature:
                data = defaultdict(list)
                with self.archive.open(encoding='utf-8-sig', newline='') as source:
                    for row in csv.DictReader(source):
                        try:
                            at = datetime.fromisoformat(row['timestamp'])
                            if at.tzinfo is None:
                                continue
                            speed = float(row['speed_kmh']) if row['speed_kmh'] else None
                            data[row['road_name'], row['direction']].append((at.astimezone(UTC), speed))
                        except (ValueError, KeyError, TypeError):
                            continue
                for seq in data.values():
                    seq.sort(key=lambda p: p[0])
                self.index, self.signature = data, signature
            return reversed(self.index.get((road['name'], road['direction']), ()))

    def _predict(self, rid, name, direction, records):
        road = self.driver.road_by_id[rid]
        if (road['name'], road['direction']) != (name, direction):
            return None
        rows = [{'queried_at': t.isoformat(), 'speed_kmh': v} for t, v in records]
        result, _ = self.driver.compute(road, records[-1][0], rows)
        return result

    def select(self, road, meta, now):
        # Always read SQLite first; cache only the frozen model output, keyed by
        # exact input values and timestamps, never the decision to fall back.
        with self.driver.connect() as conn:
            cursor = conn.execute("""SELECT queried_at,speed_kmh FROM observations
                WHERE road_id=? AND queried_at<=?
                ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC""",
                (road['road_id'], now.isoformat(timespec='microseconds')))
            records = latest_window(((datetime.fromisoformat(t), v) for t, v in cursor),
                                    meta['window'], now)
        source = 'sqlite'
        if not records:
            source = 'archive'
            records = latest_window(self.archive_rows(road), meta['window'], now)
        if not records:
            return None
        prediction = self.predict(road['road_id'], road['name'], road['direction'], records)
        if not prediction:
            return None
        return source, records, prediction

