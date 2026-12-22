"""Blind second solve plus a SymPy check. The result is verified, mismatch or manual."""
import random
import re
from concurrent.futures import ThreadPoolExecutor

from pydantic import ValidationError

from ..models.schemas import NumberedSolution, Solution
from ..providers import Provider, ProviderError, ask_in_parts
from . import algebra, safe_math
from .latex import to_expression

INSTRUCTIONS = """Solve each maths question on your own and carefully. Treat every question separately and
return one entry per question with the same 'id'.
- 'answer': the final answer. 'answer_values': the final numbers or expressions in plain
  calculator syntax (3/4, 2*x+1, sqrt(2)) with explicit * and no units, else empty.
- If there are options, 'correct_option' is the 0-based index of the right one, or null if none
  or more than one is right.
- If there are 'left' and 'right' lists, 'matches' gives for each left item the 0-based index of
  its partner in the right list.
- 'check': formalise the problem so software can test the result. kind 'evaluate' with an
  expression whose value is the answer, or kind 'solve' with one equation in one variable
  (for example 2*x+3 = 7) and the variable name. Use kind 'none' if neither fits.
- Set 'solvable' to false if the question is ambiguous, wrong or needs a missing figure."""


def shuffled_right(question: dict) -> list[int]:
    """Stable shuffle of matching answers: position -> index into pairs."""
    order = list(range(len(question["pairs"])))
    random.Random(question["text"] + str(len(order))).shuffle(order)
    if order == sorted(order) and len(order) > 1:
        order = order[1:] + order[:1]
    return order


def _text_key(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum() or ch in "-/.")


def values_in(answer: str) -> list[str]:
    """Read values from a typed answer such as '$x = 2$ or $x = 3$'."""
    text = answer.replace("$", "")
    if re.search(r"\([^()]*,[^()]*\)", text):
        return []  # an ordered pair or interval: leave it to a person
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)  # 1,000 is one number
    text = re.sub(r"\\%|%|\^\{?\\circ\}?|\\circ|\\text\{[^}]*\}", "", text)
    text = re.sub(r"\bRs\.?\s*", "", text)
    parts = re.split(r",|;|\bor\b|\band\b", text)
    cleaned = [re.sub(r"(?<=[\d}])\s+[A-Za-z]{1,10}\.?$", "", re.sub(r"^\s*[A-Za-z]\s*=", "", part).strip(" .")) for part in parts]
    return [to_expression(part.strip()) for part in cleaned if part.strip()]


def _compare(question: dict, solution: Solution, values: list[str]) -> bool | None:
    """Does the blind solution agree with the proposed answer?"""
    if question["type"] == "mcq":
        return solution.correct_option == question["correct_option"]
    if question["type"] == "matching":
        order = shuffled_right(question)
        expected = [order.index(i) for i in range(len(order))]
        return solution.matches == expected if solution.matches else None
    same = safe_math.values_match(values, solution.answer_values)
    if same is not None:
        return same
    # Words rather than maths: only an exact match counts, anything else needs a person.
    if solution.answer and _text_key(solution.answer) == _text_key(question["answer"]):
        return True
    return None


def _needs_person(question: dict) -> tuple[str, str] | None:
    if question["type"] == "proof":
        return "manual", "Proofs and derivations always need your check."
    if question["needs_figure"]:
        return "manual", "Drawings and figure-based questions always need your check."
    return None


def _as_sent(question: dict, number: int) -> dict:
    """What the second solver sees. The proposed answer is never included."""
    data = {"id": number, "type": question["type"], "text": question["text"]}
    if question["type"] == "mcq":
        data["options"] = question["options"]
    if question["type"] == "matching":
        data["left"] = [p["left"] for p in question["pairs"]]
        data["right"] = [question["pairs"][i]["right"] for i in shuffled_right(question)]
    return data


TWO_RIGHT = "Two of the options are equal, so there may be two right answers."


def _options_clash(question: dict) -> bool:
    return question.get("type") == "mcq" and safe_math.all_different(
        [to_expression(o) for o in question["options"]]) is False


def _judge(question: dict, solution: Solution) -> tuple[str, str]:
    if _options_clash(question):  # before anything can call it verified
        return "mismatch", TWO_RIGHT
    factored = algebra.restates(question["text"], question["answer"])  # no model needed
    if factored is False:
        return "mismatch", "SymPy shows the answer is not equal to the expression in the question (or a factor can be factorised further)."
    if factored:
        return "verified", "The answer equals the expression in the question (checked with SymPy)."
    if not solution.solvable:
        return "manual", "The second solver could not solve this as written."

    values = question["answer_values"] or values_in(question["answer"])
    agrees = _compare(question, solution, values)
    proven = None
    if question["type"] != "matching":
        proven = safe_math.check_problem(solution.check.kind, solution.check.expression,
                                         solution.check.variable, values)

    theirs = solution.answer or ", ".join(solution.answer_values)
    if agrees is False:
        return "mismatch", f"The second solver disagrees. It answered: {theirs or 'no single option'}"
    if proven is False and agrees:
        # The solver's own formalisation may be what is wrong, so do not call the answer wrong.
        return "manual", ("The second solver agrees, but the automatic SymPy check, which that solver wrote, "
                          f"does not ({solution.check.expression}). Check this one yourself.")
    if proven is False:
        return "mismatch", f"SymPy disagrees with the answer, using: {solution.check.expression}"
    if agrees or proven:
        note = "Second solver agrees" if agrees else "SymPy confirms the answer"
        if agrees and proven:
            note += " and SymPy confirms it"
        return "verified", note + "."
    return "manual", f"Could not compare automatically. Second solver answered: {theirs}"


def verify_questions(provider: Provider, questions: list[dict]) -> list[tuple[str, str] | None]:
    """Check every question with one model request. None means the reply skipped it."""
    results = [_needs_person(q) for q in questions]
    pending = [i for i, result in enumerate(results) if result is None]
    if not pending:
        return results

    full = NumberedSolution.model_json_schema()
    defs = full.pop("$defs", {})
    schema = {"type": "object", "required": ["items"], "$defs": {**defs, "Solution": full},
              "properties": {"items": {"type": "array", "items": {"$ref": "#/$defs/Solution"}}}}
    reply = ask_in_parts(provider, "solve", INSTRUCTIONS, [_as_sent(questions[i], i) for i in pending],
                         lambda part: {"questions": part}, schema)

    solutions = {}
    for entry in reply:
        try:
            solution = NumberedSolution.model_validate(entry)
        except ValidationError:
            continue
        if solution.id in pending:
            solutions.setdefault(solution.id, solution)
    if not solutions:
        raise ProviderError("The checking reply did not match the expected format. Try again.")
    with ThreadPoolExecutor(4) as pool:  # the SymPy checks run in separate processes
        judged = pool.map(lambda i: (i, _judge(questions[i], solutions[i])), solutions)
        for i, result in judged:
            results[i] = result
    return results


def verify_question(provider: Provider, question: dict) -> tuple[str, str]:
    result = verify_questions(provider, [question])[0]
    if result is None:
        raise ProviderError("The checking reply skipped this question. Try again.")
    return result


def algebra_corrections(questions: list[dict]) -> list[tuple[dict, str, str]]:
    """Factorising questions whose stored status disagrees with the SymPy check (no model needed).

    This fixes worksheets made before the check existed: a wrong answer never stays 'verified'.
    """
    judged = [q for q in questions
              if q["check_status"] != "unchecked" and "Edited by you" not in (q.get("check_note") or "")]
    with ThreadPoolExecutor(4) as pool:  # each check is its own SymPy process
        results = list(pool.map(_judge_factors, judged))
    return [(q, status, note) for q, (status, note) in zip(judged, results)
            if status and status != q["check_status"]]


def _judge_factors(question: dict) -> tuple[str | None, str]:
    factored = algebra.restates(question["text"], question["answer"])
    if factored is None:
        return None, ""
    if _options_clash(question):
        return "mismatch", TWO_RIGHT
    if factored is False:
        return "mismatch", ("SymPy shows the answer is not equal to the expression in the question "
                            "(or a factor can be factorised further).")
    return "verified", "The answer equals the expression in the question (checked with SymPy)."
