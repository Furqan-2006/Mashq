import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings, load_settings
from app.pipeline import estimate, generate, latex, render, safe_math, verify
from app.pipeline.exercises import parse_exercises
from app.providers import FakeProvider, ProviderError, TooLarge, make_provider
from app.providers.base import parse_json
from app.providers.chain import ChainProvider
from app.providers.gemini import GeminiProvider
from app.providers.openai_compatible import OpenAICompatibleProvider


def question(**changes):
    base = {"type": "short", "difficulty": "easy", "text": "Solve $x + 3 = 10$.", "options": [],
            "correct_option": None, "pairs": [], "answer": "x = 7", "answer_values": ["7"],
            "solution_steps": [], "needs_figure": False, "source_page": 1, "marks": 2, "image_path": None}
    return {**base, **changes}


def test_correct_answer_is_verified():
    assert verify.verify_question(FakeProvider(), question())[0] == "verified"


def test_wrong_answer_is_flagged():
    status, _ = verify.verify_question(FakeProvider(), question(answer="x = 8", answer_values=["8"]))
    assert status == "mismatch"


def test_wrong_mcq_key_is_flagged():
    q = question(type="mcq", options=["8", "7", "6", "5"], correct_option=0, answer="8", answer_values=["8"])
    assert verify.verify_question(FakeProvider(), q)[0] == "mismatch"


def test_proofs_are_manual():
    assert verify.verify_question(FakeProvider(), question(type="proof"))[0] == "manual"


@pytest.mark.parametrize("kind, expression, values, expected", [
    ("solve", "x^2 - 5*x + 6 = 0", ["2", "3"], True),
    ("solve", "x^2 - 5*x + 6 = 0", ["2"], False),
    ("evaluate", "1/3 + 1/6", ["0.5"], True),
    ("evaluate", "sqrt(2)", ["1.414"], True),
    ("evaluate", "2*(x+1)", ["2*x+2"], True),
    ("evaluate", "7*8", ["54"], False),
])
def test_sympy_checks(kind, expression, values, expected):
    assert safe_math.check_problem(kind, expression, "x", values) is expected


@pytest.mark.parametrize("bad", [
    "__import__('os').system('id')", "x.__class__", "open('f')", "[1,2]", "lambda: 1",
    "'a'*10", "foo(1)", "10**13 + 1" + "0" * 400, "True",
])
def test_hostile_expressions_are_rejected(bad):
    with pytest.raises(safe_math.Rejected):
        safe_math.parse_tree(bad)


def test_huge_powers_do_not_hang():
    assert safe_math.check_problem("evaluate", "9**9**9**9", "", ["1"]) is None


def test_time_estimate_matches_the_formula():
    # (4 base + 0 reading) * 1.0 * 1.1 = 4.4, rounded up to 5
    assert estimate.estimate_questions(9, [{"type": "short", "difficulty": "medium", "text": ""}]) == 5
    assert estimate.estimate_request(9, {"easy": 0, "medium": 0, "hard": 0}, ["mcq"]) == 0


def test_document_escapes_model_text():
    worksheet = {"title": "<script>a</script>", "grade": 9, "mode": "quiz", "estimated_minutes": 5}
    out = render.build_html(worksheet, [question(text="<img src=x onerror=alert(1)>")], key=True)
    assert "<img src=x" not in out and "<script>a" not in out


def orders(read="m", write="m", check="m"):
    return {job: tuple(v.split()) for job, v in {"read": read, "write": write, "check": check}.items()}


def gemini(handler):
    return GeminiProvider("k", orders(), httpx.Client(transport=httpx.MockTransport(handler)))


def test_gemini_request_and_reply():
    def handler(request):
        assert request.headers["x-goog-api-key"] == "k"
        assert "key=" not in str(request.url)
        assert json.loads(request.content)["contents"][0]["parts"][0]["inline_data"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}]})

    assert gemini(handler).generate_json("extract", "i", {}, {}, b"img") == {"a": 1}


def test_gemini_errors_are_reported():
    provider = gemini(lambda r: httpx.Response(400, json={"error": {"message": "bad key"}}))
    with pytest.raises(ProviderError, match="bad key"):
        provider.generate_json("solve", "i", {}, {})


def test_single_backslash_latex_is_repaired():
    reply = {"candidates": [{"content": {"parts": [{"text": '{"a": ["$\\frac{1}{2} \\times 3$\\nnext"]}'}]}}]}
    provider = gemini(lambda r: httpx.Response(200, json=reply))
    assert provider.generate_json("solve", "i", {}, {}) == {"a": ["$\\frac{1}{2} \\times 3$\nnext"]}


def chain(handler, calls):
    def record(request):
        calls.append(request.url.path.split("/")[-1].split(":")[0])
        return handler(calls[-1], request)

    chained = "one two three"
    return GeminiProvider("k", orders(chained, chained, chained),
                          httpx.Client(transport=httpx.MockTransport(record)))


OK = {"candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}]}


def test_busy_models_fall_back_in_order():
    calls = []

    def handler(model, request):
        if model == "one":
            return httpx.Response(503, json={"error": {"message": "busy"}})
        if model == "two":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json=OK)

    provider = chain(handler, calls)
    assert provider.generate_json("solve", "i", {}, {}) == {"ok": 1}
    assert calls == ["one", "two", "three"]
    provider.generate_json("solve", "i", {}, {})
    assert calls[3:] == ["three"]  # busy models rest for a while


def test_all_models_busy_gives_one_clear_error(monkeypatch):
    monkeypatch.setattr("app.providers.gemini.RETRY_WAIT_SECONDS", 0)
    calls = []
    provider = chain(lambda m, r: httpx.Response(429, json={}), calls)
    with pytest.raises(ProviderError, match="one returned error 429; two.*three"):
        provider.generate_json("solve", "i", {}, {})
    assert len(calls) == 6


def test_each_job_uses_its_own_model_and_pages_are_high_resolution():
    seen = []

    def handler(request):
        model = request.url.path.split("/")[-1].split(":")[0]
        seen.append((model, json.loads(request.content)["generationConfig"].get("mediaResolution")))
        return httpx.Response(200, json=OK)

    provider = GeminiProvider("k", orders("reader", "writer", "checker"),
                              httpx.Client(transport=httpx.MockTransport(handler)))
    provider.generate_json("extract", "i", {}, {}, b"img")
    provider.generate_json("exercises", "i", {}, {})
    provider.generate_json("vary", "i", {}, {})
    provider.generate_json("solve", "i", {}, {})
    assert seen == [("reader", "MEDIA_RESOLUTION_HIGH"), ("writer", None), ("writer", None), ("checker", None)]


def test_stray_latex_backslashes_do_not_break_json():
    raw = r'{"a": "$x \, \{y\} \\ z$ \u00b1 \underline{q}\n"}'
    assert parse_json(raw) == {"a": "$x \\, \\{y\\} \\ z$ \u00b1 \\underline{q}\n"}


CONTENT = [{"title": "T", "page": 9, "markdown": (
    "Some theory about $7$.\n\n### Worked examples\nSolve $x + 1 = 2$.\n\n### Exercises\n"
    "2. Convert the following into decimal fractions.\n(i) $\\dfrac{5}{8}$\n(ii) $\\dfrac{4}{18}$")}]


class Scripted:
    def __init__(self, **replies):
        self.replies = replies

    def generate_json(self, task, *args, **kwargs):
        return {"items": self.replies[task]}


def exercise(item, instruction="Convert the following into decimal fractions."):
    return {"ref": "2", "instruction": instruction, "item": item, "page": 9, "difficulty": "easy"}


def test_numbered_exercises_are_read_without_a_model():
    found = generate.list_exercises(None, CONTENT)  # no provider needed
    assert [(e["ref"], e["instruction"], e["item"]) for e in found] == [
        ("2(i)", "Convert the following into decimal fractions.", "$\\dfrac{5}{8}$"),
        ("2(ii)", "Convert the following into decimal fractions.", "$\\dfrac{4}{18}$")]


def test_exercise_layouts():
    text = ("## Exercise 4.6\n1. Find the remainder when\n   (i) $x^3 - 1$ is divided by $(x - 1)$ "
            "&nbsp; (ii) $p(x)$ is divided by $x$\n4. Find $m$, if\nthe remainders match.\n"
            "## 4.3 Synthetic Division\n1. Not an exercise.")
    found = parse_exercises("Remainder Theorem", text, 100)
    assert [(e["ref"], e["item"]) for e in found] == [
        ("1(i)", "$x^3 - 1$ is divided by $(x - 1)$"), ("1(ii)", "$p(x)$ is divided by $x$"),
        ("4", "Find $m$, if the remainders match.")]


def test_model_listed_items_must_be_in_the_book():
    provider = Scripted(exercises=[
        exercise("$\\frac{5}{8}$"),
        exercise("$\\frac{3}{7}$"),            # not in the book
        exercise("Solve $x + 1 = 2$.", ""),      # a worked example
        exercise("$\\frac{4}{18}$", "Explain why these repeat."),  # invented instruction
    ])
    prose = [{**CONTENT[0], "markdown": CONTENT[0]["markdown"].replace("2. ", "Exercise: ")
              .replace("(i) ", "").replace("(ii) ", "")}]
    assert [e["item"] for e in generate.list_exercises(provider, prose)] == ["$\\frac{5}{8}$"]


@pytest.mark.parametrize("new, allowed", [
    ("$\\frac{7}{16}$", True),
    ("$\\frac{-3}{20}$", True),
    ("$\\sqrt{5} + 8$", False),
    ("Explain why $\\frac{5}{8}$ terminates.", False),
])
def test_only_values_may_change(new, allowed):
    assert generate.only_values_changed("$\\frac{5}{8}$", new) is allowed


def test_question_keeps_the_books_instruction():
    variant = {"id": 0, "type": "short", "item": "$\\frac{7}{16}$", "answer": "0.4375"}
    provider = Scripted(vary=[variant])
    [record] = generate.generate_questions(provider, 9, [exercise("$\\frac{5}{8}$")], {"easy": 1}, ["short"])
    assert record["text"] == "Convert the following into decimal fractions.\n$\\frac{7}{16}$"


def test_rewritten_questions_are_rejected():
    variant = {"id": 0, "type": "short", "item": "Why is this rational?", "answer": "a"}
    with pytest.raises(ProviderError):
        generate.generate_questions(Scripted(vary=[variant]), 9, [exercise("$\\frac{5}{8}$")],
                                    {"easy": 1}, ["short"])


@pytest.mark.parametrize("raw, fixed", [
    ("$0.4166..., recurring", "$0.4166...$, recurring"),
    ("\\sqrt{6}", "$\\sqrt{6}$"),
    ("Tick (\\checkmark) the correct statements.", "Tick $(\\checkmark)$ the correct statements."),
    ("\\frac{3}{5} is an example of irrational number.", "$\\frac{3}{5}$ is an example of irrational number."),
    ("Since 7 is not 0, \\frac{3}{7} is rational.", "Since 7 is not $0, \\frac{3}{7}$ is rational."),
    ("Divide x^3 - 6x^2 + 11x by the factor.", "Divide $x^3 - 6x^2 + 11x$ by the factor."),
    ("$a$, then $\\frac{1}{2}$", "$a$, then $\\frac{1}{2}$"),
    ("Rational number", "Rational number"),
])
def test_bare_latex_gets_delimiters(raw, fixed):
    assert latex.delimit(raw) == fixed
    assert latex.delimit(fixed) == fixed


def test_changing_a_constant_is_not_a_value_change():
    assert not generate.only_values_changed("Why is pi ($\\pi$) irrational?", "Why is $e$ irrational?")


@pytest.mark.parametrize("instruction, difficulty, expected", [
    ("Represent the following rational numbers on number line.", "medium", ["short"]),
    ("Tick (\\checkmark) the correct statements.", "easy", ["mcq", "short"]),
    ("Simplify the following.", "easy", ["mcq", "short"]),
    ("Fill the following blanks.", "easy", ["short"]),
    ("Prove the following.", "hard", ["mcq", "short", "long", "proof"]),
])
def test_types_fit_the_exercise(instruction, difficulty, expected):
    source = {"instruction": instruction, "item": "$\\frac{1}{2}$", "difficulty": difficulty}
    assert generate.allowed_types(source, ["mcq", "short", "long", "proof"]) == expected


def test_shared_instruction_is_printed_once():
    shared = "Convert the following."
    worksheet = {"title": "t", "grade": 9, "mode": "worksheet", "estimated_minutes": 5,
                 "requested": {"exercises": [{"instruction": shared}]}}
    questions = [question(text=f"{shared}\n$\\frac{{{n}}}{{8}}$") for n in (3, 5, 7)]
    assert render.build_html(worksheet, questions, key=False).count(shared) == 1


def backup(handler, read_model=""):
    return OpenAICompatibleProvider("https://backup.example/v1", "bk", "small", read_model,
                                    client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_backup_takes_over_when_gemini_is_rate_limited():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append((str(request.url), request.headers["authorization"], body))
        if "response_format" in body:
            return httpx.Response(400, json={})
        return httpx.Response(200, json={"choices": [{"message": {"content": '```json\n{"ok": 2}\n```'}}]})

    limited = GeminiProvider("k", orders(), httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(429, json={}))), rounds=1)
    chain_provider = ChainProvider([limited, backup(handler, "eyes")])
    assert chain_provider.generate_json("extract", "i", {}, {}, b"img") == {"ok": 2}
    url, auth, body = seen[-1]
    assert url == "https://backup.example/v1/chat/completions" and auth == "Bearer bk"
    assert body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_all_providers_failing_names_each_one():
    provider = ChainProvider([backup(lambda r: httpx.Response(503)), backup(lambda r: httpx.Response(429))])
    with pytest.raises(ProviderError, match="error 503.*error 429"):
        provider.generate_json("solve", "i", {}, {})


def test_backup_url_must_be_encrypted():
    with pytest.raises(ValueError):
        OpenAICompatibleProvider("http://backup.example/v1", "k", "m")


def test_many_answers_are_checked_with_one_request():
    calls = []

    class Counting(FakeProvider):
        def generate_json(self, task, instructions, data, schema, image=None):
            calls.append(data)
            return super().generate_json(task, instructions, data, schema, image)

    questions = [question(), question(answer="x = 8", answer_values=["8"]), question(type="proof")]
    results = verify.verify_questions(Counting(), questions)
    assert [status for status, _ in results] == ["verified", "mismatch", "manual"]
    assert len(calls) == 1 and [q["id"] for q in calls[0]["questions"]] == [0, 1]
    assert "answer" not in json.dumps(calls[0])  # the solver is blind


def test_a_skipped_question_stays_unchecked():
    provider = Scripted(solve=[{"id": 0, "answer": "7", "answer_values": ["7"]}])
    results = verify.verify_questions(provider, [question(), question()])
    assert results[0][0] == "verified" and results[1] is None


def test_too_large_requests_are_sent_in_parts():
    sizes = []

    def handler(request):
        prompt = json.loads(request.content)["messages"][0]["content"][0]["text"]
        questions = json.loads(prompt.split("\nDATA\n")[1])["questions"]
        sizes.append(len(questions))
        if len(questions) > 2:
            return httpx.Response(413, json={"error": {"message": "Request too large"}})
        items = [{"id": q["id"], "answer": "7", "answer_values": ["7"]} for q in questions]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"items": items})}}]})

    provider = ChainProvider([backup(handler)])
    results = verify.verify_questions(provider, [question() for _ in range(5)])
    assert [status for status, _ in results] == ["verified"] * 5
    assert sizes == [5, 2, 3, 1, 2]


def test_backup_waits_when_asked(monkeypatch):
    waits = []
    monkeypatch.setattr("app.providers.openai_compatible.time.sleep", waits.append)
    replies = [httpx.Response(429, headers={"retry-after": "7"}, json={}),
               httpx.Response(200, json={"choices": [{"message": {"content": '<think>{x}</think>{"ok": 3}'}}]})]
    assert backup(lambda r: replies.pop(0)).generate_json("solve", "i", {}, {}) == {"ok": 3}
    assert waits == [7.0]


def test_a_cut_off_reply_counts_as_too_large():
    reply = {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}
    with pytest.raises(TooLarge):
        backup(lambda r: httpx.Response(200, json=reply)).generate_json("vary", "i", {}, {})


def test_choosing_follows_the_requested_difficulty():
    items = [{"instruction": f"Q{i}", "difficulty": level} for i, level in
             enumerate(["easy", "easy", "medium", "medium", "hard", "hard"])]
    chosen = generate.choose(items, {"easy": 2, "medium": 2, "hard": 2})
    assert sorted(items[i]["difficulty"] for i in chosen) == ["easy", "easy", "hard", "hard", "medium", "medium"]


def test_the_books_own_options_are_not_questions():
    text = ("## Review Exercise\n3. Tick the correct answer.\n1. The property used is\n(a) Closure (b) Associative\n"
            "(c) Identity (d) Inverse\n**4.** Simplify:**\n(i) $2^3$")
    assert [e["item"] for e in parse_exercises("Review", text, 1)] == ["$2^3$"]


def test_a_backup_reads_pages_only_if_given_a_read_model():
    with pytest.raises(ProviderError, match="not set up to read pages"):
        backup(lambda r: httpx.Response(500)).generate_json("extract", "i", {}, {}, b"img")


def nemotron(handler, **options):
    return OpenAICompatibleProvider("https://nvidia.example/v1", "nk", "writer", "eyes", check_model="solver",
                                    client=httpx.Client(transport=httpx.MockTransport(handler)), **options)


def test_nemotron_uses_a_model_per_job_and_thinks_only_when_solving():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})

    provider = nemotron(handler, max_tokens=16384, thinking=True)
    for task, image in (("extract", b"img"), ("vary", None), ("solve", None)):
        assert provider.generate_json(task, "i", {}, {}, image) == {"ok": 1}
    assert [b["model"] for b in sent] == ["eyes", "writer", "solver"]
    assert [b["chat_template_kwargs"]["enable_thinking"] for b in sent] == [False, False, True]
    assert all(b["max_tokens"] == 16384 for b in sent)


def test_an_option_the_service_rejects_is_dropped():
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body)
        if "chat_template_kwargs" in body:
            return httpx.Response(400, json={})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})

    assert nemotron(handler, thinking=True).generate_json("vary", "i", {}, {}) == {"ok": 1}
    assert len(sent) == 2


def test_a_rate_limited_nemotron_hands_over_to_gemini_at_once(monkeypatch):
    waits = []
    monkeypatch.setattr("app.providers.openai_compatible.time.sleep", waits.append)
    limited = nemotron(lambda r: httpx.Response(429, headers={"retry-after": "5"}, json={}), max_waits=0)
    backup_gemini = gemini(lambda r: httpx.Response(200, json=OK))
    assert ChainProvider([limited, backup_gemini]).generate_json("vary", "i", {}, {}) == {"ok": 1}
    assert waits == []


def settings_with(**values):
    base = {"data_dir": Path("."), "provider": "nvidia", "api_key": "", "models": orders(),
            "host": "127.0.0.1", "port": 0, "token": ""}
    return Settings(**{**base, **values})


NVIDIA = {"base_url": "https://nvidia.example/v1", "api_key": "nk", "model": "m", "read_model": "r",
          "check_model": ""}
BACKUP = {"base_url": "https://backup.example/v1", "api_key": "bk", "model": "small", "read_model": ""}


def test_provider_order():
    def names(provider):
        parts = provider.providers if isinstance(provider, ChainProvider) else [provider]
        return [getattr(p, "name", "gemini") for p in parts]

    assert names(make_provider(settings_with(nvidia=NVIDIA, api_key="g"))) == ["nvidia.example", "gemini"]
    assert names(make_provider(settings_with(provider="gemini", nvidia=NVIDIA, api_key="g",
                                             backups=(BACKUP,)))) == ["gemini", "nvidia.example", "backup.example"]
    assert names(make_provider(settings_with(nvidia=NVIDIA))) == ["nvidia.example"]
    assert names(make_provider(settings_with(provider="gemini", api_key="g"))) == ["gemini"]


def test_nvidia_key_makes_nemotron_the_default(monkeypatch):
    for name in ("MASHQ_PROVIDER", "MASHQ_NVIDIA_MODEL", "MASHQ_NVIDIA_READ_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("app.config.ROOT", Path("/nonexistent"))
    monkeypatch.setenv("NVIDIA_API_KEY", "nk")
    settings = load_settings()
    assert settings.provider == "nvidia"
    assert settings.nvidia["base_url"] == "https://integrate.api.nvidia.com/v1"
    assert settings.nvidia["read_model"].startswith("nvidia/")
