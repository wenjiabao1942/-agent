"""Resolve the optional CSV source without depending on shell working directory."""
from pathlib import Path

def default_csv(base: Path) -> Path:
    base = base.resolve()
    for parent in (base, *base.parents):
        candidate = parent / "traffic_training_data" / "traffic_observations.csv"
        if candidate.is_file():
            return candidate.resolve()
    return (base.parent / "traffic_training_data" / "traffic_observations.csv").resolve()
