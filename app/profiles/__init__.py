import json
from pathlib import Path

_DATA = json.loads((Path(__file__).parent / "grades.json").read_text(encoding="utf-8"))
DIFFICULTY = _DATA["difficulty"]


def profile_for(grade: int) -> dict:
    for band in _DATA["bands"]:
        if grade in band["grades"]:
            return band
    raise ValueError(f"No profile for grade {grade}")


def all_bands() -> list[dict]:
    return _DATA["bands"]
