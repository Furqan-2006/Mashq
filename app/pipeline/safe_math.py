"""Check model-written maths with SymPy.

SymPy's own parser uses eval, so it is never called. Expressions are parsed with
`ast` and rebuilt from a whitelist, in a child process with time and memory limits.
"""
import ast
import json
import subprocess
import sys

MAX_LENGTH = 300
MAX_NODES = 120
MAX_NUMBER = 10**12
MAX_EXPONENT = 100
TIMEOUT_SECONDS = 12

FUNCTIONS = ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "log", "ln", "exp", "abs", "factorial")


class Rejected(ValueError):
    pass


def parse_tree(text: str) -> ast.AST:
    """Return the syntax tree of one expression, or raise Rejected."""
    if not text or len(text) > MAX_LENGTH:
        raise Rejected("empty or too long")
    try:
        tree = ast.parse(text.replace("^", "**").strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise Rejected("not an expression") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise Rejected("too complex")
    allowed = (ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.Call, ast.Load,
               ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.UAdd, ast.USub)
    for node in nodes:
        if not isinstance(node, allowed):
            raise Rejected(f"{type(node).__name__} is not allowed")
        if isinstance(node, ast.Constant):
            if type(node.value) not in (int, float) or not abs(node.value) <= MAX_NUMBER:
                raise Rejected("bad constant")
        if isinstance(node, ast.Name) and not (node.id in FUNCTIONS or node.id == "pi"
                                               or (len(node.id) == 1 and node.id.isalpha())):
            raise Rejected(f"unknown name {node.id[:20]}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
                raise Rejected("unknown function")
            if node.keywords or not 1 <= len(node.args) <= 2:
                raise Rejected("bad arguments")
    return tree


def _build(node):
    import sympy as sp

    if isinstance(node, ast.Constant):
        return sp.Integer(node.value) if isinstance(node.value, int) else sp.Rational(str(node.value))
    if isinstance(node, ast.Name):
        if node.id in FUNCTIONS:
            raise Rejected("function used as a value")
        return {"pi": sp.pi, "e": sp.E, "i": sp.I}.get(node.id, sp.Symbol(node.id))
    if isinstance(node, ast.UnaryOp):
        value = _build(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Call):
        args = [_build(a) for a in node.args]
        name = node.func.id
        if name == "factorial" and not (args[0].is_Integer and 0 <= args[0] <= MAX_EXPONENT):
            raise Rejected("factorial out of range")
        fn = {"ln": sp.log, "abs": sp.Abs}.get(name) or getattr(sp, name)
        return fn(*args)
    left, right = _build(node.left), _build(node.right)
    if isinstance(node.op, ast.Add):
        return left + right
    if isinstance(node.op, ast.Sub):
        return left - right
    if isinstance(node.op, ast.Mult):
        return left * right
    if isinstance(node.op, ast.Div):
        if right == 0:
            raise Rejected("division by zero")
        return left / right
    # Powers of a bare letter are never expanded, so they can be larger.
    limit = 1000 if left.is_Symbol else MAX_EXPONENT
    if right.is_number and not abs(sp.N(right)) <= limit:
        raise Rejected("exponent too large")
    return left ** right


def _same(a, b) -> bool:
    import sympy as sp

    if sp.simplify(a - b) == 0:
        return True
    difference = a - b
    if difference.free_symbols:
        return False
    if a.is_Integer and b.is_Integer:
        return False  # exact whole numbers are never 'rounded'
    # Allow answers rounded to about three decimal places, but never treat two different
    # tiny numbers as equal.
    gap, size = abs(sp.N(difference)), max(abs(sp.N(a)), abs(sp.N(b)))
    return bool(gap < 0.0006 * max(1, size / 100) and gap <= 0.01 * size)


def _same_set(left: list, right: list) -> bool:
    return (all(any(_same(a, b) for b in right) for a in left)
            and all(any(_same(a, b) for a in left) for b in right))


def _irreducible(expression) -> bool | None:
    """True if every factor of a product cannot be factorised further over the rationals."""
    import sympy as sp

    symbols = sorted(expression.free_symbols, key=str)
    for part in sp.Mul.make_args(sp.nsimplify(expression, rational=True)):
        base = part.as_base_exp()[0]
        if base.is_number:
            continue
        if not symbols or not base.is_polynomial(*symbols):
            return None  # fractions and the like: not judged
        factors = sp.factor_list(base)[1]
        if len(factors) != 1 or factors[0][1] != 1:
            return False
    return True


def _run(job: dict) -> bool | None:
    import sympy as sp

    values = [_build(parse_tree(v)) for v in job["values"]]
    if job["kind"] == "distinct":
        return not any(_same(a, b) for i, a in enumerate(values) for b in values[:i])
    if job["kind"] == "compare":
        return _same_set(values, [_build(parse_tree(v)) for v in job["others"]])
    if job["kind"] == "factor_tex":
        constant, factors = sp.factor_list(sp.nsimplify(values[0], rational=True))
        if abs(constant) == 1 and sum(m for _, m in factors) < 2:
            return None
        parts = [] if constant == 1 else ["-" if constant == -1 else sp.latex(constant)]
        for base, power in factors:
            tex = sp.latex(base) if base.is_Symbol else f"({sp.latex(base)})"
            parts.append(tex if power == 1 else f"{tex}^{{{power}}}")
        return "".join(parts)
    if job["kind"] == "expanded":
        return sp.expand(values[0]) == values[0]
    if job["kind"] == "factorable":
        constant, factors = sp.factor_list(sp.nsimplify(values[0], rational=True))
        return abs(constant) != 1 or sum(m for _, m in factors) >= 2
    if job["kind"] == "irreducible":
        return _irreducible(values[0])
    if job["kind"] == "evaluate":
        return len(values) == 1 and _same(_build(parse_tree(job["expression"])), values[0])
    sides = job["expression"].split("=")
    if len(sides) > 2:
        return None
    equation = _build(parse_tree(sides[0]))
    if len(sides) == 2:
        equation -= _build(parse_tree(sides[1]))
    symbols = equation.free_symbols
    name = job.get("variable") or (next(iter(symbols)).name if len(symbols) == 1 else "")
    symbol = sp.Symbol(name)
    if len(symbols) != 1 or symbol not in symbols:
        return None
    roots = sp.solve(equation, symbol)
    if not roots:
        return None
    real = [r for r in roots if r.is_real is not False]
    return _same_set(values, roots) or bool(real) and _same_set(values, real)


def _call(job: dict) -> bool | str | None:
    """Run one job in a limited child process. None means it could not be decided."""
    try:
        for text in [*job["values"], *job.get("others", [])]:
            parse_tree(text)
        done = subprocess.run([sys.executable, "-I", __file__], input=json.dumps(job),
                              capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
        return json.loads(done.stdout)["result"]
    except (Rejected, subprocess.TimeoutExpired, ValueError, KeyError):
        return None


def values_match(first: list[str], second: list[str]) -> bool | None:
    if not first or not second:
        return None
    return _call({"kind": "compare", "values": first, "others": second})


def fully_factored(expression: str) -> bool | None:
    """False if some factor of the product can still be factorised. None if it cannot be judged."""
    return _call({"kind": "irreducible", "values": [expression]})


def factor_latex(expression: str) -> str | None:
    """The complete factorisation over whole numbers as LaTeX, or None if there is none."""
    return _call({"kind": "factor_tex", "values": [expression]})


def is_expanded(expression: str) -> bool | None:
    """False if multiplying out would change how the expression is written (brackets still to open)."""
    return _call({"kind": "expanded", "values": [expression]})


def factorable(expression: str) -> bool | None:
    """True if the expression splits into whole-number factors (or has a common factor)."""
    return _call({"kind": "factorable", "values": [expression]})


def all_different(values: list[str]) -> bool | None:
    """False if two of the expressions are equal. Entries that are not maths are ignored."""
    usable = []
    for value in values:
        try:
            parse_tree(value)
            usable.append(value)
        except Rejected:
            pass
    return _call({"kind": "distinct", "values": usable}) if len(usable) > 1 else None


def check_problem(kind: str, expression: str, variable: str, values: list[str]) -> bool | None:
    if kind not in ("evaluate", "solve") or not expression or not values:
        return None
    return _call({"kind": kind, "expression": expression, "variable": variable, "values": values})


def _child() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    try:
        result = _run(json.load(sys.stdin))
    except Exception:
        result = None
    print(json.dumps({"result": result if result is None or isinstance(result, str) else bool(result)}))


if __name__ == "__main__":
    _child()
