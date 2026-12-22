"""Build questions from the book's exercises. Only the values may change.

1. The model lists the exercise items. Only items found word for word in the page text are kept.
2. The model rewrites each chosen item with new values. The book's instruction is copied by
   this code, and an item whose wording changed is rejected.
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from pydantic import ValidationError

from ..models.schemas import ExerciseItem, Variant
from ..profiles import DIFFICULTY, profile_for
from ..providers import Provider, ProviderError, ask_in_parts
from . import algebra
from .exercises import parse_exercises
from . import latex
from .latex import delimit, delimit_question

LEVELS = ("easy", "medium", "hard")
MARKS = {"mcq": 1, "fill_blank": 1, "matching": 3, "short": 2, "word_problem": 3, "long": 5, "proof": 5}

LIST_INSTRUCTIONS = """List the exercise questions in this textbook content. Copy, never write.
- Only questions the student is asked to do in an exercise. Ignore explanations, definitions,
  tables and worked examples.
- One entry for each sub-part. 'instruction' is the shared instruction copied exactly, and 'item'
  is that one sub-part copied exactly, without its label such as (i).
- For a question without sub-parts, put the whole question in 'item' and leave 'instruction' empty.
- 'ref' is its number in the book, such as 2(iv). 'topic' and 'page' come from the content entry.
- 'difficulty' rates the item using the descriptions below."""

VARY_INSTRUCTIONS = """Each task is one exercise question from a textbook. For every task, return one entry with the
same 'id'.
- 'item': copy the task's item and change only its numbers. Keep every word, symbol and constant
  (pi stays pi, e stays e). If it has no numbers, copy it unchanged. Never add, remove or merge
  parts. Do not repeat the instruction.
- Choose numbers that give a sensible answer at this grade, and differ from anything in 'avoid'.
- 'type': use the task's 'preferred_type' unless the task cannot sensibly be asked that way,
  then another of its 'allowed_types'.
- mcq: 4 distinct 'options', 'correct_option' is the 0-based index of the only right one. No
  two options may be equal in value, even if written differently. Each
  option answers everything the instruction asks: for 'convert and classify', give both the
  converted value and the class. If the task has 'true_false', the options are exactly
  ["True", "False"].
- 'answer' is the final answer to your item and 'solution_steps' the worked solution.
- All maths in LaTeX between $...$, including in options and answers. Write a blank as _____
  outside the maths.
- 'answer_values': if the answer is numbers or algebraic expressions, list them in plain
  calculator syntax (3/4, 2*x+1, sqrt(2)), with explicit * and no units. Otherwise leave empty.
- Set 'needs_figure' to true if it cannot be answered without a diagram."""

log = logging.getLogger("uvicorn.error")


def plain(text: str) -> str:
    """Reduce Markdown and LaTeX to the characters that matter when comparing wording."""
    text = re.sub(r"&[a-z]+;|\\(left|right|displaystyle|quad|qquad)(?![a-z])|\\[,;! ]", " ", text)
    text = re.sub(r"\\[dt]frac", r"\\frac", text)
    return re.sub(r"[\s$*{}.,:;()\[\]]+", "", text).lower()


def _shape(item: str) -> str:
    """The item with every number replaced by #, keeping brackets and the + or - between terms."""
    text = re.sub(r"&[a-z]+;|\\(left|right|displaystyle|quad|qquad)(?![a-z])|\\[,;! ]", " ", item)
    text = re.sub(r"\\[dt]frac", r"\\frac", text)
    text = re.sub(r"[\s$*.,:;]+", "", text).lower()
    text = re.sub(r"\d+", "#", text)
    text = re.sub(r"([\^_])\{(#|[a-z])\}", r"\1\2", text)  # x^{2} is x^2
    text = re.sub(r"(?<![#a-z\\^_])([a-z]+)", r"#\1", text)  # x is 1x, so giving it a coefficient is a value change
    text = re.sub(r"(^|[({\[=*/^<>])[+-]", r"\1", text)  # a sign in front of a number is part of the value
    return text.replace("+", "\u00b1").replace("-", "\u00b1")


def numbers_unchanged(original: str, new: str) -> bool:
    """True if an item with numbers came back word for word."""
    return bool(re.search(r"\d", original)) and plain(original) == plain(new)


def only_values_changed(original: str, new: str) -> bool:
    return _shape(original) == _shape(new)


def without_examples(markdown: str) -> str:
    """Drop 'Worked examples' sections, so they can never become questions."""
    kept, skipping = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith("#"):
            skipping = "worked example" in line.lower()
        if not skipping:
            kept.append(line)
    return "\n".join(kept)


def _schema(model) -> dict:
    full = model.model_json_schema()
    defs = full.pop("$defs", {})
    return {"type": "object", "required": ["items"], "$defs": {**defs, model.__name__: full},
            "properties": {"items": {"type": "array", "items": {"$ref": f"#/$defs/{model.__name__}"}}}}


def _items(raw: list, model) -> list:
    out = []
    for entry in raw[:600]:
        try:
            out.append(model.model_validate(entry))
        except ValidationError:
            continue
    return out


def list_exercises(provider: Provider, content: list[dict]) -> list[dict]:
    """content is a list of {title, markdown, page}.

    Numbered exercises are read in code. A model is asked only about topics that mention an
    exercise but are not laid out that way.
    """
    found, unclear = [], []
    for c in content:
        markdown = without_examples(c["markdown"])
        parsed = parse_exercises(c["title"], markdown, c["page"])
        found += parsed
        if not parsed and "exercise" in f"{c['title']} {markdown}".lower():
            unclear.append({**c, "markdown": markdown})
    if unclear:
        try:
            found += _list_with_model(provider, unclear)
        except ProviderError:
            if not found:
                raise
    unique = {(plain(e["instruction"]), plain(e["item"])): e for e in found}
    if not unique:
        raise ProviderError("No exercise questions were found. Choose pages or topics that include an exercise.")
    return list(unique.values())


def _list_with_model(provider: Provider, content: list[dict]) -> list[dict]:
    cleaned = [{"topic": c["title"], "page": c["page"], "markdown": c["markdown"]} for c in content]
    instructions = LIST_INSTRUCTIONS + "\n" + "\n".join(f"{k.title()}: {v}" for k, v in DIFFICULTY.items())
    reply = ask_in_parts(provider, "exercises", instructions, cleaned,
                         lambda part: {"content": part}, _schema(ExerciseItem))
    book = plain(" ".join(c["markdown"] for c in cleaned))
    found, seen = [], set()
    for entry in _items(reply, ExerciseItem):
        key = plain(entry.instruction) + "|" + plain(entry.item)
        if not plain(entry.item) or key in seen:
            continue
        if plain(entry.item) not in book or plain(entry.instruction) not in book:
            continue  # not in the book
        seen.add(key)
        record = entry.model_dump()
        if record["page"] not in {c["page"] for c in content}:
            record["page"] = None
        found.append(record)
    return found


def choose(exercises: list[dict], counts: dict, used: dict[int, int] | None = None) -> list[int]:
    """Pick one exercise index per wanted question.

    Unused items come first. After that, matching the requested difficulty is weighed
    against taking too many items from one exercise.
    """
    used = dict(used or {})
    per_instruction: dict[str, int] = {}
    chosen = []
    for level in (lv for lv in LEVELS for _ in range(counts.get(lv, 0))):
        best = min(range(len(exercises)), key=lambda i: (
            used.get(i, 0),
            2 * abs(LEVELS.index(exercises[i]["difficulty"]) - LEVELS.index(level))
            + per_instruction.get(exercises[i]["instruction"], 0), i))
        used[best] = used.get(best, 0) + 1
        group = exercises[best]["instruction"]
        per_instruction[group] = per_instruction.get(group, 0) + 1
        chosen.append(best)
    return chosen


def is_drawing(source: dict) -> bool:
    wording = f"{source['instruction']} {source['item']}".lower()
    return bool(re.search(r"\b(draw|construct|plot|sketch|shade|graphically)\b|\b(on|the) (a |the )?(number line|graph)", wording))


def is_true_false(source: dict) -> bool:
    wording = source["instruction"].lower()
    return bool(re.search(r"\btick\b.*\bstatement|\btrue or false\b", wording))


def allowed_types(source: dict, types: list[str]) -> list[str]:
    """Which of the chosen types suit this exercise item without changing what it asks."""
    allowed = [t for t in types if t != "matching"]
    wording = f"{source['instruction']} {source['item']}".lower()
    if is_true_false(source):
        return [t for t in allowed if t in ("mcq", "short")]
    if re.search(r"\bfill\b|___|\\box\b", wording):  # blanks to fill, never turned into options
        return [t for t in allowed if t in ("fill_blank", "short")][:1]
    if is_drawing(source):
        return [t for t in allowed if t in ("short", "long")][:1]
    if re.search(r"\bprove\b|\bshow that\b|\bverify\b", wording):  # the working is the answer
        allowed = [t for t in allowed if t != "mcq"] or allowed
    if not re.search(r"\bprove\b|\bshow that\b", wording):
        allowed = [t for t in allowed if t != "proof"]
    if source["difficulty"] == "easy" and len(allowed) > 1:
        allowed = [t for t in allowed if t != "long"]  # a quick item is not a long question
    return allowed


def _reject_reason(variant: Variant, source: dict, types: list[str]) -> str | None:
    """Why a written question cannot be used, in words for the teacher. None if it can."""
    if variant.type not in types:
        return "used a question type that was not ticked"
    if not only_values_changed(source["item"], variant.item):
        return "changed more than the values of the book's question"
    if numbers_unchanged(source["item"], variant.item) and not re.search(
            r"\b(prove|show that|verify)\b", f"{source['instruction']} {source['item']}".lower()):
        return "gave the book's question with the same numbers"
    if variant.type == "mcq":
        options = variant.options
        if is_true_false(source):
            if [plain(o) for o in options] != ["true", "false"]:
                return "had wrong options for a true/false question"
        elif len(options) != 4 or len({plain(o) for o in options}) != 4:
            return "did not have four different options"
        if variant.correct_option is None or not 0 <= variant.correct_option < len(options):
            return "did not say which option is right"
    elif not (variant.answer or variant.solution_steps):
        return "came without an answer"
    if variant.type != "mcq" and not re.search(r"[A-Za-z0-9]", variant.answer.replace("_", "")) \
            and not re.search(r"[A-Za-z0-9]", " ".join(variant.solution_steps)):
        return "came with a blank answer"
    if any("?" in part for t in (variant.answer, *variant.solution_steps) for part in latex.MATH.split(t)[1::2]):
        return "had an unfinished answer (a ? left in the maths)"
    if any(latex.broken_maths(t) for t in (variant.item, variant.answer, *variant.solution_steps)):
        return "had maths that could not be shown (broken symbols)"
    return None


def _record(variant: Variant, source: dict, types: list[str]) -> dict | None:
    if _reject_reason(variant, source, types):
        return None
    kind, options = variant.type, variant.options
    instruction, item = source["instruction"].strip(), variant.item.strip()
    text = f"{instruction}\n{item}" if instruction else item
    return delimit_question({
        "type": kind, "difficulty": source["difficulty"], "topic": source["ref"], "text": text,
        "options": options if kind == "mcq" else [],
        "correct_option": variant.correct_option if kind == "mcq" else None, "pairs": [],
        "answer": options[variant.correct_option] if kind == "mcq" else variant.answer,
        "answer_values": variant.answer_values, "solution_steps": variant.solution_steps,
        "source_page": source["page"], "marks": MARKS[kind],
        # A drawing cannot be checked automatically.
        "needs_figure": variant.needs_figure or is_drawing(source),
    })


def count_exercises(content: list[dict], types: list[str]) -> dict:
    """How many exercise items the chosen topics offer for these types. Reads the page text only.

    'unclear' counts topics that mention an exercise but are not laid out in a way the code can
    read; a model would be asked about those when the questions are written.
    """
    usable, unclear = 0, 0
    for c in content:
        markdown = without_examples(c["markdown"])
        parsed = parse_exercises(c["title"], markdown, c["page"])
        usable += sum(bool(allowed_types(e, types)) for e in parsed)
        unclear += not parsed and "exercise" in f"{c['title']} {markdown}".lower()
    return {"usable": usable, "unclear": unclear}


def generate_questions(provider: Provider, grade: int, exercises: list[dict], counts: dict,
                       types: list[str], avoid: list[str] | None = None,
                       earlier: list[dict] | None = None, report: dict | None = None) -> list[dict]:
    """May return fewer than requested. report, if given, is filled with 'asked' and 'rejected' (reason -> count).

    avoid: question texts already on this sheet. earlier: questions on other sheets of the set.
    """
    exercises = [e for e in exercises if allowed_types(e, types)]
    if not exercises:
        raise ProviderError("None of these exercises suit the ticked question types. Tick 'Short'.")
    avoid = list(avoid or [])
    seen = {plain(text) for text in avoid}
    used = {i: sum(plain(e["item"]) in text for text in seen) for i, e in enumerate(exercises)}
    for i, e in enumerate(exercises):
        used[i] += sum((q["topic"], q["source_page"]) == (e["ref"], e["page"]) for q in earlier or [])
    for q in earlier or []:
        avoid.append(q["text"])
        # Another sheet may repeat a question that has no numbers to change.
        if re.search(r"\d", q["text"]):
            seen.add(plain(q["text"]))
    pending = dict(enumerate(choose(exercises, counts, used)))  # task id -> exercise index
    instructions = f"{VARY_INSTRUCTIONS}\n\nGrade {grade}. Language: {profile_for(grade)['language']}"
    accepted: list[dict] = []
    rejected: dict[str, int] = {}
    asked = len(pending)

    def reject(reason: str) -> None:
        rejected[reason] = rejected.get(reason, 0) + 1

    for _attempt in range(3):
        if not pending:
            break
        tasks = []
        for task, i in pending.items():
            allowed = allowed_types(exercises[i], types)
            usual = [t for t in allowed if t != "word_problem"] or allowed
            tasks.append({"id": task, "allowed_types": allowed, "preferred_type": usual[task % len(usual)],
                          "true_false": is_true_false(exercises[i]),
                          **{k: exercises[i][k] for k in ("instruction", "item")}})
        taken = avoid + [a["text"] for a in accepted]
        reply = ask_in_parts(provider, "vary", instructions, tasks,
                             lambda part: {"tasks": part, "types": types, "avoid": taken[-40:]},
                             _schema(Variant))
        candidates = []
        variants = _items(reply, Variant)
        for _ in range(max(0, len(reply) - len(variants))):
            reject("were not in the format the app expects")
        for variant in variants:
            if variant.id not in pending:
                continue
            source = exercises[pending[variant.id]]
            reason = _reject_reason(variant, source, allowed_types(source, types))
            if reason:
                reject(reason)
                continue
            candidates.append((variant.id, _record(variant, source, allowed_types(source, types)), source))
        # A factorisation that does not multiply back is the writer's mistake: reject it, so it is asked again.
        with ThreadPoolExecutor(4) as pool:  # each check runs SymPy in its own process
            judged = list(pool.map(lambda c: algebra.restates(c[1]["text"], c[1]["answer"]), candidates))
            # New values often leave a quartic that does not factorise; the book's own always does.
            workable = list(pool.map(lambda c: not (algebra.factorable(f"{c[2]['instruction']}\n{c[2]['item']}")
                                                    and algebra.factorable(c[1]["text"]) is False), candidates))
        for (task, record, _), verdict, can in zip(candidates, judged, workable):
            if not can:
                reject("did not factorise with whole numbers after the values were changed")
                continue
            ok = verdict is not False
            if record["type"] != "mcq" and verdict is not True:
                # The writer could not factorise it, but SymPy can: the answer is worked out, not guessed.
                computed = algebra.computed_answer(record["text"])
                if computed:
                    record["answer"], record["answer_values"] = delimit(computed), []
                    record["solution_steps"] = [delimit(f"Factorise completely: {computed}")]
                    ok = True
            if not ok:
                reject("had a wrong answer that SymPy caught (a factorisation that did not multiply back or was not complete, or a product that was not equal)")
                continue
            if task not in pending or plain(record["text"]) in seen:
                reject("repeated a question already on the sheet")
                continue
            seen.add(plain(record["text"]))
            accepted.append(record)
            del pending[task]

    if report is not None:
        report.update(asked=asked, rejected=rejected)
    if pending:
        log.warning("Only %d of %d questions came back usable; the rest were not valid variants of their exercises",
                    len(accepted), len(accepted) + len(pending))
    if not accepted:
        raise ProviderError("No usable questions came back. Try again or change the settings.")
    accepted.sort(key=lambda r: (types.index(r["type"]), LEVELS.index(r["difficulty"])))
    return accepted
