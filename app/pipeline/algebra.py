"""Checks that need no model: does a factorisation multiply back to its question?"""
import re

from . import safe_math
from .latex import to_expression

FACTORISE = re.compile(r"\bfactori[sz]e\b|\bresolve into factors\b|\bfactors? of\b", re.I)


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

    True: yes, and the answer is a product. False: the answer is a different expression, or the
    same one not written as a product. None: not a factorising question, or not maths this code can read.
    """
    instruction, _, item = text.partition("\n")
    if not FACTORISE.search(instruction):
        return None
    given, wanted = _maths(item), _maths(answer) or [answer]
    if len(given) != 1 or len(wanted) != 1:
        return None
    asked, factors = to_expression(given[0]), to_expression(wanted[0])
    same = safe_math.values_match([asked], [factors])
    if same is None:
        return None
    if not same:
        return False
    # Equal, but the factors must really be a product, not the expression written again.
    return _is_product(factors) and re.sub(r"\s", "", factors) != re.sub(r"\s", "", asked)
