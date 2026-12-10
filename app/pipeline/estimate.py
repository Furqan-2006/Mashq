import math

from ..profiles import profile_for

BASE_MINUTES = {
    "mcq": {"easy": 1, "medium": 1.5, "hard": 2.5},
    "short": {"easy": 2, "medium": 4, "hard": 6},
    "long": {"easy": 5, "medium": 8, "hard": 12},
}
# Types without their own row in the design's table borrow the closest one.
TIME_ROW = {"mcq": "mcq", "fill_blank": "mcq", "matching": "short", "short": "short",
            "word_problem": "short", "long": "long", "proof": "long"}
ASSUMED_WORDS = 25


def _total(base: float, words: float, profile: dict) -> int:
    if base <= 0:
        return 0
    minutes = (base + words / profile["reading_wpm"]) * profile["time_factor"] * 1.1
    return math.ceil(round(minutes / 5, 6)) * 5


def estimate_questions(grade: int, questions: list[dict]) -> int:
    base = sum(BASE_MINUTES[TIME_ROW[q["type"]]][q["difficulty"]] for q in questions)
    words = 0
    for q in questions:
        parts = [q["text"], *q.get("options", [])]
        parts += [side for p in q.get("pairs", []) for side in (p["left"], p["right"])]
        words += sum(len(part.split()) for part in parts)
    return _total(base, words, profile_for(grade))


def estimate_request(grade: int, counts: dict, types: list[str]) -> int:
    """Estimate before generation, assuming the types are spread evenly."""
    base = sum(
        count * sum(BASE_MINUTES[TIME_ROW[t]][level] for t in types) / len(types)
        for level, count in counts.items()
    )
    return _total(base, ASSUMED_WORDS * sum(counts.values()), profile_for(grade))
