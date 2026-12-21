"""Regression tests for problems found in a review of the first version."""
import json
import subprocess

from app.models.schemas import Variant
from app.pipeline import generate, safe_math, verify
from app.pipeline.exercises import parse_exercises
from app.profiles import all_bands
from app.providers.base import repair_latex


def test_a_choose_block_does_not_swallow_later_lettered_questions():
    text = ("### Exercises\n1. Choose the correct option: the value of $2+2$ is\n(a) 3 (b) 4 (c) 5 (d) 6\n"
            "2. Factorise the following.\n(a) $x^2-1$ (b) $x^2-4$ (c) $x^2-9$ (d) $x^2-16$\n3. Solve $x+1=3$")
    refs = [e["ref"] for e in parse_exercises("Exercises", text, 1)]
    assert refs == ["2(a)", "2(b)", "2(c)", "2(d)", "3"]


def test_changed_brackets_or_structure_are_rejected_but_new_values_and_signs_pass():
    same = generate.only_values_changed
    assert not same("$2(x+3)$", "$2x+3$")
    assert not same("$\\frac{1}{2}+3$", "$\\frac{1+2}{3}$")
    assert same("$3x^2+5$", "$7x^{2}-9$")
    assert same("$-3x+5$", "$4x+8$")
    assert same("$\\frac{3}{4}+\\frac{1}{2}$", "$\\frac{5}{6}+\\frac{2}{3}$")


def test_the_books_own_numbers_are_not_a_new_question():
    source = {"instruction": "Solve:", "item": "$3x+7=22$", "difficulty": "easy", "ref": "1", "page": 1}
    book = Variant(id=1, item="$3x+7=22$", type="short", answer="x=5", answer_values=["5"], solution_steps=["s"])
    assert "same numbers" in generate._reject_reason(book, source, ["short"])
    new = book.model_copy(update={"item": "$3x+7=31$", "answer": "x=8"})
    assert generate._reject_reason(new, source, ["short"]) is None
    proof = {"instruction": "Show that", "item": "$\\sqrt{2}$ is irrational", "difficulty": "hard", "ref": "2", "page": 1}
    kept = Variant(id=1, item="$\\sqrt{2}$ is irrational", type="proof", answer="a", solution_steps=["s"])
    assert generate._reject_reason(kept, proof, ["proof"]) is None


def test_different_whole_numbers_are_never_equal_but_rounding_still_is():
    assert safe_math.values_match(["1000000"], ["1000005"]) is False
    assert safe_math.values_match(["1000000"], ["1000000"]) is True
    assert safe_math.values_match(["1/3"], ["0.333"]) is True


def test_matching_is_not_offered_because_it_is_never_generated():
    assert all("matching" not in band["types"] for band in all_bands())


def test_latex_commands_starting_with_n_survive_a_lost_backslash():
    value = repair_latex(json.loads('{"a": "x \\neq 0, y \\ne 1, z \\notin A"}'))["a"]
    assert value == "x \\neq 0, y \\ne 1, z \\notin A"
    assert repair_latex("Solve it\nnow") == "Solve it\nnow"


def test_answers_with_units_commas_and_percent_signs_are_read():
    assert verify.values_in("$1,000$") == ["1000"]
    assert verify.values_in("$25$ cm") == ["25"]
    assert verify.values_in("Rs. 12,500") == ["12500"]
    assert verify.values_in("$15\\%$") == ["15"]
    assert verify.values_in("$(2, 3)$") == []
    assert verify.values_in("$x = 2$ or $x = -3$") == ["2", "-3"]


def test_the_ignore_file_covers_private_files():
    for path in ("material/book.txt", ".claude/settings.local.json", ".env", "data/mashq.db"):
        done = subprocess.run(["git", "check-ignore", "-q", path], capture_output=True)
        assert done.returncode == 0, path


def test_the_stop_button_is_wired():
    from app.config import APP
    script = (APP / "static" / "app.js").read_text()
    assert '$("stop").addEventListener("click"' in script and "state.stop = true" in script
