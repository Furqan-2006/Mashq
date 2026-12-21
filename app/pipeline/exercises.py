"""Read the numbered exercise questions straight from the page text, without a model.

The text is the Markdown from the reading step (possibly corrected by the teacher), so every
item is exactly what is on the Content screen.
"""
import re

HEADING = re.compile(r"^\s*(#+\s*)?((review|miscellaneous|revision)\s+)?(exercises?\b.*)$", re.I)
NUMBERED = re.compile(r"^\s*(?:\*\*)?(\d{1,2})[.)](?:\*\*)?(?:\s+(.*))?$")  # a bare "6." is a number too
JUST_A_NUMBER = re.compile(r"^\s*\d{1,2}[.)]?\s*$")
CHOOSE = re.compile(r"correct (answer|option)|\bchoose\b|\bencircle\b", re.I)
# (i), (ii), (a) ... at the start of a line or after a space.
IMPERATIVE = re.compile(r"^\s*(factori[sz]e|simplify|solve|find|evaluate|expand|calculate|prove|show|verify|express|convert|write|add|subtract|multiply|divide|draw|construct|plot|determine|compute|reduce|resolve)\b", re.I)
# (i), (ii), (a) ... at the start of a line or after a space.
LABEL = re.compile(r"(?:^|(?<=\s))\(([ivx]{1,5}|[a-h])\)(?=\s|\$)")


def _difficulty(instruction: str, item: str) -> str:
    """A rough rating from the wording and the length of the maths."""
    wording = f"{instruction} {item}".lower()
    size = len(re.sub(r"\\[a-z]+|[\s${}()]", "", item))
    if re.search(r"\b(prove|verify|show that)\b", wording) or size > 45:
        return "hard"
    if size <= 14 or re.search(r"\b(identify|tick|conjugate)\b", wording):
        return "easy"
    return "medium"


def _is_option_list(question: dict) -> bool:
    """A book's own multiple choice block: its (a) to (d) are options, not questions."""
    labels = {label for label, _ in question["parts"]}
    if not labels:  # the header line of such a block
        return bool(CHOOSE.search(question["lead"]))
    return labels <= set("abcd") and bool(CHOOSE.search(question["heading"]))


def parse_exercises(title: str, markdown: str, page: int) -> list[dict]:
    """Items under an exercise heading. Without one, numbered questions that have sub-parts."""
    return (_parse(title, markdown, page, "exercise" in title.lower())
            or [item for item in _parse(title, markdown, page, None) if "(" in item["ref"]])


def _parse(title: str, markdown: str, page: int, inside: bool | None) -> list[dict]:
    """inside: whether the text starts within an exercise. None ignores headings."""
    markdown = re.sub(r"&[a-z]+;", "   ", markdown)
    ignore_headings = inside is None
    questions: list[dict] = []  # {number, lead, parts: [[label, text]]}
    current = None
    heading = ""  # the last numbered instruction that asked to choose an answer
    for line in markdown.replace("**", "").splitlines():
        if line.lstrip().startswith("#") or HEADING.match(line) and len(line) < 40:
            inside, current = ignore_headings or bool(HEADING.match(line)), None
            continue
        if not (inside or ignore_headings) or not line.strip() or line.lstrip().startswith("|"):
            continue
        numbered = NUMBERED.match(line)
        if numbered:
            text = numbered[2] or ""
            if CHOOSE.search(text):
                heading = text
            elif IMPERATIVE.match(text):
                heading = ""  # a new instruction ends the earlier 'choose' block
            current = {"number": numbered[1], "lead": "", "parts": [], "heading": heading or text}
            questions.append(current)
            line = text
        if current is None:
            continue
        pieces = LABEL.split(line)  # [before, label, text, label, text, ...]
        before = pieces[0].strip()
        if before:
            if current["parts"]:
                current["parts"][-1][1] += " " + before
            else:
                current["lead"] = f"{current['lead']} {before}".strip()
        current["parts"] += [[label, text.strip()] for label, text in zip(pieces[1::2], pieces[2::2])]

    found = []
    for q in questions:
        if _is_option_list(q):
            continue
        parts = [(label, text.strip(" ,;")) for label, text in q["parts"]]
        entries = ([(f"{q['number']}({label})", q["lead"], text) for label, text in parts] if parts
                   else [(q["number"], "", q["lead"])])
        for ref, instruction, item in entries:
            if item and not JUST_A_NUMBER.match(item) and "unreadable" not in item.lower():
                found.append({"ref": ref, "instruction": instruction, "item": item, "topic": title,
                              "page": page, "difficulty": _difficulty(instruction, item)})
    return found
