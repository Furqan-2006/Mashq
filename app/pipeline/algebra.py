"""Checks that need no model: does a factorisation multiply back, does a product equal its answer?"""
import re

from . import safe_math
from .latex import to_expression

FACTORISE = re.compile(r"\bfactori[sz]e\b|\bresolve into factors\b|\bfactors? of\b", re.I)

# "Find product of", "Expand", "Simplify": the answer must equal the expression (letters only, so
# a rounded log-table answer is never judged here).
EXPRESSION = re.compile(r"\bproduct\b|\bexpand\b|\bsimplify\b", re.I)
MULTIPLY_OUT = re.compile(r"\bproduct\b|\bexpand\b", re.I)


def _maths(text: str) -> list[str]:
    return [m.strip() for m in re.findall(r"\$([^$]+)\$", text) if m.strip() not in (r"\qquad", r"\quad")]


def _is_product(expression: str) -> bool:
    """True if no + or - stands outside brackets (a leading sign is fine)."""
    depth = 0
    for i, ch in enumerate(expression.strip()):
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0 and ch in "+-" and i > 0 and expression.strip()[i - 1] not in "^*/(":
            return False
    return True


def restates(text: str, answer: str) -> bool | None:
    """For a 'factorise' question: do the factors multiply back to the expression?

    True: yes, and the answer is a product with no factor that splits further. False: the answer is a different expression, or the
    same one not written as a product. None: not a factorising question, or not maths this code can read.
    """
    instruction, _, item = text.partition("\n")
    factorising = bool(FACTORISE.search(instruction))
    if not factorising and not EXPRESSION.search(instruction):
        return None
    given, wanted = _maths(item), _maths(answer) or [answer]
    if len(given) != 1 or len(wanted) != 1:
        return None
    asked, factors = to_expression(given[0]), to_expression(wanted[0])
    if not factorising and not re.search(r"[A-Za-z]", re.sub(r"sqrt|pi", "", asked)):
        return None
    same = safe_math.values_match([asked], [factors])
    if same is None:
        return None
    if not same:
        return False
    if not factorising:
        # Equal is not enough: the question itself is equal. The answer must do what was asked.
        if re.sub(r"\s", "", factors) == re.sub(r"\s", "", asked):
            return False
        if MULTIPLY_OUT.search(instruction):
            return safe_math.is_expanded(factors) is not False
        return True
    # Equal, but the factors must really be a product, not the expression written again.
    if not (_is_product(factors) and re.sub(r"\s", "", factors) != re.sub(r"\s", "", asked)):
        return False
    # "Factorise" means completely: a quadratic left inside a bracket that still splits is not done.
    return safe_math.fully_factored(factors) is not False


def factorable(text: str) -> bool | None:
    """For a 'factorise' question: can the expression be factorised with whole numbers at all?

    A variant with changed values often cannot, even when the book's own exercise can.
    None: not a factorising question, or not maths this code can read.
    """
    instruction, _, item = text.partition("\n")
    given = _maths(item)
    if not FACTORISE.search(instruction) or len(given) != 1:
        return None
    return safe_math.factorable(to_expression(given[0]))


def computed_answer(text: str) -> str | None:
    """The correct complete factorisation, worked out by SymPy, as '$...$'. None if there is none."""
    instruction, _, item = text.partition("\n")
    given = _maths(item)
    if not FACTORISE.search(instruction) or len(given) != 1:
        return None
    tex = safe_math.factor_latex(to_expression(given[0]))
    return f"${tex}$" if tex else None
