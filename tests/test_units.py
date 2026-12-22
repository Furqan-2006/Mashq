import json
import time
from pathlib import Path

import httpx
import pytest

from app.config import Settings, load_settings
from app.pipeline import estimate, extract, generate, latex, render, safe_math, verify
from app.pipeline.exercises import parse_exercises
from app.providers import FakeProvider, ProviderError, TooLarge, make_provider
from app.providers.base import parse_json, repair_latex
from app.providers.chain import ChainProvider
from app.providers.gemini import GeminiProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.providers.pool import PoolProvider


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
    ("Prove the following.", "hard", ["short", "long", "proof"]),
    ("Verify that the following hold.", "hard", ["short", "long"]),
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


def test_a_reply_that_trickles_forever_is_abandoned(monkeypatch):
    monkeypatch.setattr("app.providers.openai_compatible.DEADLINE_SECONDS", 0.05)

    def trickle():
        while True:
            time.sleep(0.01)
            yield b" "

    with pytest.raises(ProviderError, match="ReadTimeout"):
        backup(lambda r: httpx.Response(200, content=trickle())).generate_json("solve", "i", {}, {})


def test_openrouter_reads_without_reasoning_and_explains_payment_errors():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(402, json={})

    router = OpenAICompatibleProvider("https://openrouter.ai/api/v1", "k", "m", "m",
                                      httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderError, match="end in :free"):
        router.generate_json("extract", "i", {}, {}, b"img")
    assert bodies[0]["reasoning"] == {"enabled": False}


def test_tiny_numbers_are_not_all_equal():
    assert safe_math.values_match(["-0.000001"], ["-10**-18"]) is False
    assert safe_math.values_match(["0.083"], ["1/12"]) is True


@pytest.mark.parametrize("text, same_as", [
    (r"$m^{140}$", "m**140"), (r"$\frac{3^{7}}{4^{7}}$", "(3/4)**7"), (r"$10x^{6} y^{9}$", "10*x**6*y**9"),
    (r"$5(\sqrt{3} - \sqrt{2})$", "5*sqrt(3)-5*sqrt(2)"), (r"$2\pi r$", "2*pi*r"), ("0.375", "3/8"),
])
def test_latex_answers_can_be_compared(text, same_as):
    assert safe_math.values_match([latex.to_expression(text)], [same_as]) is True


def test_words_are_not_turned_into_maths():
    with pytest.raises(safe_math.Rejected):
        safe_math.parse_tree(latex.to_expression("Rational number"))


def test_two_equal_options_are_flagged():
    q = question(type="mcq", options=[r"$\left(\frac{3}{4}\right)^{7}$", "$1$", r"$\frac{3^{7}}{4^{7}}$", "$2$"],
                 correct_option=0, answer="a")
    status, note = verify.verify_questions(Scripted(solve=[{"id": 0, "correct_option": 0}]), [q])[0]
    assert status == "mismatch" and "equal" in note


def test_paren_delimiters_become_dollars():
    assert repair_latex(r"Solve \( x+1 \) and \[y\]") == "Solve $x+1$ and $$y$$"


def test_continued_exercise_without_a_heading_is_found():
    text = "4. Verify the following.\n(i) $2+3i$\n(ii) $1-i$\n\n### Theory\n1. A plain numbered remark."
    assert [e["ref"] for e in parse_exercises("Conjugates", text, 23)] == ["4(i)", "4(ii)"]


def test_a_malformed_page_reply_is_retried():
    class Flaky:
        replies = [{"topics": "oops"}, {"topics": [{"title": "T", "markdown": "m"}]}]

        def generate_json(self, *args):
            return self.replies.pop(0)

    assert extract.extract_page(Flaky(), b"").topics[0].title == "T"


POOLS = {"read": ("eyes-1", "eyes-2"), "write": ("w-1", "w-2"), "check": ("c-1",)}


def pool_with(answers, **options):
    """answers: model -> status code (200 answers). Returns the pool and the models asked, in order."""
    asked = []

    def handler(request):
        model = json.loads(request.content)["model"]
        asked.append(model)
        if answers.get(model, 200) == 200:
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})
        return httpx.Response(answers[model], json={})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return PoolProvider("k", POOLS, client=client, **options), asked


def test_each_job_uses_its_own_pool():
    pool, asked = pool_with({})
    for task, image in (("extract", b"img"), ("exercises", None), ("solve", None)):
        assert pool.generate_json(task, "i", {}, {}, image) == {"ok": 1}
    assert asked == ["eyes-1", "w-1", "c-1"]


def test_a_busy_model_hands_over_and_then_rests():
    pool, asked = pool_with({"eyes-1": 429})
    pool.generate_json("extract", "i", {}, {}, b"img")
    pool.generate_json("extract", "i", {}, {}, b"img")
    assert asked == ["eyes-1", "eyes-2", "eyes-2"]  # the second page skips the resting model


def test_a_rested_model_is_tried_again():
    pool, asked = pool_with({"eyes-1": 503}, rest=0)
    pool.generate_json("extract", "i", {}, {}, b"img")
    pool.generate_json("extract", "i", {}, {}, b"img")
    assert asked == ["eyes-1", "eyes-2", "eyes-1", "eyes-2"]


def test_resting_models_are_used_when_nothing_else_is_left():
    pool, asked = pool_with({"c-1": 503})
    with pytest.raises(ProviderError, match="error 503"):
        pool.generate_json("solve", "i", {}, {})
    with pytest.raises(ProviderError):
        pool.generate_json("solve", "i", {}, {})
    assert asked == ["c-1", "c-1"]  # not given up on, only tried last


def test_a_model_that_wants_payment_rests_longer():
    pool, _ = pool_with({"w-1": 402})
    pool.generate_json("vary", "i", {}, {})
    assert pool.resting_until["w-1"] - time.monotonic() > 600


def test_every_model_failing_names_each_one():
    pool, _ = pool_with({"w-1": 503, "w-2": 429})
    with pytest.raises(ProviderError, match="w-1.*w-2"):
        pool.generate_json("vary", "i", {}, {})


def test_a_pool_without_models_for_a_job_is_skipped():
    pool = PoolProvider("k", {"write": ("w",)})
    with pytest.raises(ProviderError, match="no models"):
        pool.generate_json("extract", "i", {}, {}, b"img")


def clean_env(monkeypatch):
    for name in ("MASHQ_PROVIDER", "OPENROUTER_API_KEY", "MASHQ_POOL_READ", "MASHQ_POOL_WRITE",
                 "MASHQ_POOL_CHECK", "MASHQ_BACKUP_URL", "MASHQ_BACKUP_KEY", "MASHQ_BACKUP_MODEL",
                 "MASHQ_BACKUP2_URL", "MASHQ_BACKUP2_KEY", "MASHQ_BACKUP2_MODEL", "MASHQ_BACKUP2_READ_MODEL",
                 "NVIDIA_API_KEY", "MASHQ_LOCAL_READS", "MASHQ_LOCAL_WRITES", "MASHQ_LOCAL_MODEL",
                 "MASHQ_LOCAL_READ_MODEL", "MASHQ_LOCAL_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("app.config.ROOT", Path("/nonexistent"))


def test_an_openrouter_key_makes_a_pool_with_default_models(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "ok")
    pools = load_settings().openrouter["pools"]
    assert set(pools) == {"read", "write", "check"} and all(pools.values())
    assert len(pools["write"]) > 1 and len(pools["check"]) > 1


def test_the_pool_can_be_set_by_hand(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "ok")
    monkeypatch.setenv("MASHQ_POOL_READ", "a/one:free, b/two")
    assert load_settings().openrouter["pools"]["read"] == ("a/one:free", "b/two")


def test_an_openrouter_backup_becomes_the_pool_and_keeps_its_models_first(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setenv("MASHQ_BACKUP2_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("MASHQ_BACKUP2_KEY", "ok")
    monkeypatch.setenv("MASHQ_BACKUP2_MODEL", "mine/writer")
    monkeypatch.setenv("MASHQ_BACKUP2_READ_MODEL", "mine/reader")
    settings = load_settings()
    assert settings.backups == ()  # no second, separate OpenRouter provider
    assert settings.openrouter["api_key"] == "ok"
    assert settings.openrouter["pools"]["read"][0] == "mine/reader"
    assert settings.openrouter["pools"]["write"][0] == "mine/writer"


def test_the_pool_comes_after_other_backups():
    settings = settings_with(provider="backup", backups=(BACKUP,), api_key="g",
                             openrouter={"api_key": "ok", "pools": POOLS})
    names = [getattr(p, "name", "gemini") for p in make_provider(settings).providers]
    assert names == ["backup.example", "openrouter.ai pool", "gemini"]


def test_a_local_model_reads_pages_over_plain_http_on_this_computer():
    sent = []

    def handler(request):
        sent.append((str(request.url), json.loads(request.content)["model"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})

    local = OpenAICompatibleProvider("http://localhost:11434/v1", "local", "writer", "eyes",
                                     client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert local.generate_json("extract", "i", {}, {}, b"img") == {"ok": 1}
    assert sent == [("http://localhost:11434/v1/chat/completions", "eyes")]


def test_a_local_model_gets_longer_than_a_cloud_one(monkeypatch):
    monkeypatch.setattr("app.providers.openai_compatible.DEADLINE_SECONDS", 0.05)

    def slow():
        for _ in range(8):
            time.sleep(0.01)
            yield b" "
        yield b'{"choices": [{"message": {"content": "{\\"ok\\": 1}"}}]}'

    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=slow())))
    patient = OpenAICompatibleProvider("http://localhost:11434/v1", "local", "m", "m", client=client, deadline=5)
    assert patient.generate_json("vary", "i", {}, {}) == {"ok": 1}
    impatient = OpenAICompatibleProvider("https://x.example/v1", "k", "m", "m", client=client, max_waits=0)
    with pytest.raises(ProviderError, match="could not be reached"):
        impatient.generate_json("vary", "i", {}, {})


def test_local_settings_and_order(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.delenv("MASHQ_LOCAL_READ_MODEL", raising=False)
    assert load_settings().local is None
    monkeypatch.setenv("MASHQ_LOCAL_READ_MODEL", "vision:4b")
    assert load_settings().local is None  # switched off until a job is turned on
    monkeypatch.setenv("MASHQ_LOCAL_READS", "1")
    monkeypatch.setenv("MASHQ_LOCAL_WRITES", "1")
    local = load_settings().local
    assert local["base_url"] == "http://localhost:11434/v1" and local["model"] == "vision:4b"

    def names(provider):
        return [getattr(p, "name", "gemini") for p in provider.providers]

    assert names(make_provider(settings_with(provider="gemini", api_key="g", local=local))) == ["gemini", "localhost"]
    assert names(make_provider(settings_with(provider="local", api_key="g", local=local))) == ["localhost", "gemini"]
    with pytest.raises(ValueError, match="MASHQ_LOCAL_READ_MODEL"):
        make_provider(settings_with(provider="local", api_key="g"))


def test_hybrid_reads_locally_and_uses_the_cloud_for_the_rest():
    asked = []

    def serving(name, status=200):
        def handler(request):
            asked.append(name)
            if status != 200:
                return httpx.Response(status, json={})
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})
        return httpx.Client(transport=httpx.MockTransport(handler))

    local = OpenAICompatibleProvider("http://localhost:11434/v1", "local", "m", "m", client=serving("local"))
    cloud = OpenAICompatibleProvider("https://backup.example/v1", "bk", "m", "m", client=serving("cloud"))
    from app.providers.chain import SplitProvider
    hybrid = SplitProvider(ChainProvider([local, cloud]), ChainProvider([cloud, local]))
    for task, image in (("extract", b"img"), ("exercises", None), ("solve", None)):
        hybrid.generate_json(task, "i", {}, {}, image)
    assert asked == ["local", "cloud", "cloud"]


def test_hybrid_falls_back_to_a_cloud_reader_when_local_fails():
    local = OpenAICompatibleProvider("http://localhost:11434/v1", "local", "m", "m",
                                     client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    cloud = OpenAICompatibleProvider("https://x.example/v1", "k", "m", "m", client=httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]}))))
    from app.providers.chain import SplitProvider
    assert SplitProvider(ChainProvider([local, cloud]), cloud).generate_json("extract", "i", {}, {}, b"i") == {"ok": 1}


def test_hybrid_settings_build_two_orders():
    local = {"base_url": "http://localhost:11434/v1", "api_key": "local", "read_model": "m", "model": "m"}
    provider = make_provider(settings_with(provider="hybrid", api_key="g", backups=(BACKUP,), local=local))
    names = lambda p: [getattr(x, "name", "gemini") for x in p.providers]
    assert names(provider.reading) == ["localhost", "backup.example", "gemini"]
    assert names(provider.other) == ["backup.example", "gemini", "localhost"]
    assert make_provider(settings_with(provider="hybrid", api_key="g")).__class__.__name__ == "GeminiProvider"


def test_a_note_after_a_value_in_the_env_file_is_ignored(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        'MASHQ_LOCAL_READ_MODEL=vision:4b\nMASHQ_LOCAL_READS=1\nMASHQ_LOCAL_WRITES=yes\nMASHQ_LOCAL_MODEL=  # empty: the same\n'
        'MASHQ_LOCAL_TIMEOUT=900  # seconds\nMASHQ_TOKEN="a #b"\n')
    for name in ("MASHQ_LOCAL_READ_MODEL", "MASHQ_LOCAL_MODEL", "MASHQ_LOCAL_TIMEOUT", "MASHQ_TOKEN",
                 "MASHQ_LOCAL_READS", "MASHQ_LOCAL_WRITES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("app.config.ROOT", tmp_path)
    settings = load_settings()
    assert settings.local["model"] == "vision:4b" and settings.local["deadline"] == 900
    assert settings.token == "a #b"


def test_an_empty_numbered_line_does_not_swallow_the_next_number():
    text = "### Exercises\n\n1.  \n2.  \n3.  \n4.  \n5.  \n6.\n(i)  \n(ii)  \n"
    assert parse_exercises("Exercise questions", text, 90) == []


def test_a_numbered_question_after_empty_ones_is_still_found():
    text = "### Exercises\n\n1.  \n2. Factorize $x^2-1$\n6.\n"
    assert [e["item"] for e in parse_exercises("Exercise 4", text, 90)] == ["Factorize $x^2-1$"]


def test_the_services_own_error_message_is_shown():
    body = {"error": {"message": "request exceeds\nthe available context size (4096 tokens)"}}
    provider = backup(lambda r: httpx.Response(500, json=body))
    with pytest.raises(ProviderError, match=r"error 500 for small \(request exceeds the available context"):
        provider.generate_json("vary", "i", {}, {})


def test_a_context_too_small_for_the_page_is_reported_as_too_large():
    body = {"error": {"message": "request (4327 tokens) exceeds the available context size (4096 tokens)"}}
    with pytest.raises(TooLarge):
        backup(lambda r: httpx.Response(400, json=body)).generate_json("vary", "i", {}, {})


FACTORISING = [
    ("Factorize:\n$y^2+8y-112$", "$(y+14)(y-8)$", False),  # expands to y^2+6y-112
    ("Factorize:\n$y^2+6y-112$", "$(y+14)(y-8)$", True),
    ("Factorize:\n$x^2y^2 - 0.2xy + 0.01$", "$(xy-0.1)^2$", True),
    ("Resolve into factors:\n$y^4-10y^2-24$ $\\qquad$", "$(y^2-12)(y^2+2)$", True),
    ("Find the factors of:\n$(x+1)(x+2)(x+3)(x+4)-36$", "$(x^2+5x+6)(x^2+5x-2)$", False),
    ("Factorize:\n$(x-3)(x-4)-x^2$", "$(x-3)(x-4)-x^2$", False),  # not factorised at all
    ("Factorize:\n$x^2-1$", "$(x^2-1)+0$", False),
    ("Factorize:\n$b^4+b^2+2$", "Cannot be factored over the integers", None),
    ("Solve:\n$x+x=4$", "$2$", None),  # not a question this check covers
    # Right product, but a bracket still splits: "factorise" means completely.
    ("Find the factors of:\n$6a^2+16ab+8b^2$", "$2(3a^2+8ab+4b^2)$", False),
    ("Find the factors of:\n$6a^2+16ab+8b^2$", "$2(3a+2b)(a+2b)$", True),
    ("Factorize:\n$3a^3b^3-27a^2b^4+54ab^5$", "$3ab^3(a^2-9ab+18b^2)$", False),
    ("Factorize:\n$16(p+q)^2-8(p+q)r^2+r^4$", "$(4(p+q)-r^2)^2$", True),
    ("Factorize:\n$x^2y^2-0.4xy+0.04$", "$(xy-0.2)^2$", True),
    # Products: the changed values must keep the identity, or the formula answer is wrong.
    ("Find product of\n$(\\frac{5}{2}b+\\frac{3}{5b})(\\frac{25b^2}{4}+\\frac{9}{25b^2}-1)$",
     "$\\frac{125b^3}{8}+\\frac{27}{125b^3}$", False),
    ("Find product of\n$(2x^2+3y^2)(4x^4-6x^2y^2+9y^4)$", "$8x^6+27y^6$", True),
    ("Find the product\n$57.86 \\times 4.385$", "$253.7$", None),  # numbers only: not judged
]


@pytest.mark.parametrize("text, answer, expected", FACTORISING)
def test_factors_must_multiply_back_to_the_question(text, answer, expected):
    from app.pipeline import algebra
    assert algebra.restates(text, answer) is expected


def test_a_wrong_factorisation_is_a_mismatch_even_if_the_second_solver_agrees():
    from app.models.schemas import Solution
    question = {"type": "short", "text": "Factorize:\n$y^2+8y-112$", "answer": "$(y+14)(y-8)$",
                "answer_values": ["(y+14)*(y-8)"], "needs_figure": 0, "options": [], "pairs": [], "correct_option": None}
    agreeing = Solution(answer="(y+14)(y-8)", answer_values=["(y+14)*(y-8)"], solvable=True)
    assert verify._judge(question, agreeing)[0] == "mismatch"
    question.update(text="Factorize:\n$y^2+6y-112$")
    assert verify._judge(question, Solution(solvable=False))[0] == "verified"


def test_the_writer_is_asked_again_when_its_factors_do_not_multiply_back():
    exercises = [{"ref": "1(i)", "instruction": "Factorize:", "item": "$y^2+6y-112$", "topic": "E", "page": 1,
                  "difficulty": "easy"}]
    replies = iter([
        {"items": [{"id": 0, "type": "short", "item": "$y^2+8y-112$", "answer": "$(y+14)(y-8)$",
                    "solution_steps": ["x"]}]},
        {"items": [{"id": 0, "type": "short", "item": "$y^2+6y-91$", "answer": "$(y+13)(y-7)$",
                    "solution_steps": ["x"]}]}])

    class Writer(FakeProvider):
        def generate_json(self, task, instructions, data, schema, image=None):
            return next(replies)

    made = generate.generate_questions(Writer(), 9, exercises, {"easy": 1}, ["short"])
    assert len(made) == 1 and "y^2+6y-91" in made[0]["text"]


def test_a_model_that_cannot_run_without_reasoning_is_asked_to_reason_briefly():
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body.get("reasoning"))
        if body.get("reasoning") == {"enabled": False}:
            return httpx.Response(400, json={"error": {"message": "Reasoning is mandatory for this endpoint"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})

    provider = OpenAICompatibleProvider("https://openrouter.ai/api/v1", "k", "m", "m",
                                        client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert provider.generate_json("vary", "i", {}, {}) == {"ok": 1}
    assert sent == [{"enabled": False}, {"effort": "low"}]


def test_the_report_says_why_questions_were_rejected():
    exercises = [{"ref": f"1({n})", "instruction": "Factorize:", "item": f"$y^2+6y-{n}$", "topic": "E", "page": 1,
                  "difficulty": "easy"} for n in (112, 91, 40)]

    def entry(task, item, answer, **extra):
        return {"id": task, "type": "short", "item": item, "answer": answer, "solution_steps": ["x"], **extra}

    class Writer(FakeProvider):
        def generate_json(self, task, instructions, data, schema, image=None):
            wrote = {0: entry(0, "$y^2+4y-12$", "$(y+6)(y-2)$"),    # right, with new numbers
                     1: entry(1, "$y^2+9y-90$", "$(y+13)(y-7)$"),     # factors do not multiply back
                     2: entry(2, "Find the roots of $y^2+6y-40$", "$y=4$")}  # changed the wording
            return {"items": [wrote[t["id"]] for t in data["tasks"]]}

    report = {}
    made = generate.generate_questions(Writer(), 9, exercises, {"easy": 3}, ["short"], report=report)
    assert len(made) == 2 and report["asked"] == 3  # the wrong factors were replaced by SymPy's
    from app.pipeline import algebra
    assert all(algebra.restates(q["text"], q["answer"]) is True for q in made)
    assert any("more than the values" in reason for reason in report["rejected"])


def test_what_the_service_said_decides_whether_to_retry():
    from app.feedback import classify
    assert classify("api.groq.com asks to wait 26 seconds") == {"kind": "busy", "retry": True, "wait": 45}
    assert classify("api.groq.com asks to wait 100 seconds")["wait"] == 100
    assert classify("openrouter.ai could not be reached (ReadTimeout)")["kind"] == "slow"
    assert classify("localhost could not be reached (ConnectError)")["kind"] == "unreachable"
    assert classify("openrouter.ai wants payment for m")["retry"] is False
    assert classify("api.groq.com returned error 401 for m")["kind"] == "key"
    assert classify("something nobody has seen") == {"kind": "other", "retry": False, "wait": 0}


def test_layout_leftovers_from_the_page_are_removed_but_maths_is_kept():
    assert latex.delimit("Factorize:\n$x^4+5x^2+4$ \\\\") == "Factorize:\n$x^4+5x^2+4$"
    assert latex.delimit("Factorize:\n$y^4-10y^2-24$ $\\qquad$") == "Factorize:\n$y^4-10y^2-24$"
    assert latex.delimit("Solve $a \\\\ b$ and $x \\quad y$ now") == "Solve $a \\\\ b$ and $x \\quad y$ now"


def test_the_local_model_does_only_the_jobs_switched_on(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setenv("MASHQ_LOCAL_READ_MODEL", "vision:4b")
    monkeypatch.setenv("MASHQ_LOCAL_READS", "1")
    reads_only = load_settings().local
    assert reads_only["read_model"] == "vision:4b" and reads_only["model"] == ""
    provider = OpenAICompatibleProvider(**reads_only, client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]}))))
    assert provider.generate_json("extract", "i", {}, {}, b"img") == {"ok": 1}
    with pytest.raises(ProviderError, match="not set up to write"):
        provider.generate_json("vary", "i", {}, {})


def test_hybrid_without_a_local_reader_reads_in_the_cloud():
    provider = make_provider(settings_with(provider="hybrid", api_key="g", backups=(BACKUP,), local=None))
    assert [getattr(p, "name", "gemini") for p in provider.providers] == ["backup.example", "gemini"]


def test_display_style_and_big_brackets_do_not_stop_the_factor_check():
    from app.pipeline import algebra
    text = "Factorize the following:\n$x^2+4x^2y+5x^2y^2z$"
    assert algebra.restates(text, r"$\displaystyle x^2\bigl(1+4y+5yz\bigr)$") is False
    assert algebra.restates(text, r"$\displaystyle x^2\bigl(1+4y+5y^2z\bigr)$") is True


def test_a_thin_space_before_a_letter_does_not_hide_the_maths():
    from app.pipeline import algebra
    text = "Factorize:\n$a(x-y)-a^2b(x-y)+a^2b^2(x-y)$"
    assert algebra.restates(text, r"$(x-y)\,a\,(1-ab+ab^2)$") is True


def test_old_factorisation_statuses_are_corrected_without_a_model():
    from app.pipeline import verify
    def q(text, answer, status, note=""):
        return {"text": text, "answer": answer, "check_status": status, "check_note": note}
    rows = [q("Factorize:\n$y^2+8y-112$", "$(y+14)(y-8)$", "verified"),      # wrong, was verified
            q("Factorize:\n$y^2+6y-112$", "$(y+14)(y-8)$", "manual"),         # right, was manual
            q("Factorize:\n$y^2+6y-112$", "$(y+14)(y-8)$", "verified"),       # already right
            q("Factorize:\n$y^2+8y-112$", "$(y+14)(y-8)$", "unchecked"),      # left to the model pass
            q("Solve:\n$x+x=4$", "$2$", "manual")]                              # not covered
    fixes = verify.algebra_corrections(rows)
    assert [(f[0]["answer"], f[1]) for f in fixes] == [("$(y+14)(y-8)$", "mismatch"), ("$(y+14)(y-8)$", "verified")]


def test_a_faulty_solver_check_does_not_make_an_agreed_answer_look_wrong():
    from app.models.schemas import MathCheck, Solution
    question = {"type": "short", "text": "Simplify\n$\\sqrt[4]{16x^{-8}z^4}$", "answer": "$2x^{-2}z$",
                "answer_values": ["2*x**(-2)*z"], "needs_figure": 0, "options": [], "pairs": [], "correct_option": None}
    solver = Solution(answer="2x^{-2}z", answer_values=["2*x**(-2)*z"], solvable=True,
                      check=MathCheck(kind="evaluate", expression="2*z/(2^2)", variable=""))
    status, note = verify._judge(question, solver)
    assert status == "manual" and "yourself" in note


def test_doubled_backslashes_are_repaired_and_lost_ones_are_caught():
    from app.pipeline import latex
    assert latex.delimit("$\\\\log_a \\\\frac{75}{8}$") == "$\\log_a \\frac{75}{8}$"
    assert latex.broken_maths("$log_aleft(\\frac{(x-2)^{3/4},(x+2)^{1/3}}{,}\\right)$")
    assert not latex.broken_maths("$\\log_a \\left(\\frac{5}{2}\\right)$")
    assert not latex.broken_maths("$\\\\log_a 5$")  # repaired, so fine


def test_an_answer_with_a_question_mark_left_in_is_rejected():
    book = {"ref": "1(i)", "instruction": "Factorize:", "item": "$(x+1)(x+2)(x+3)(x+4)-36$",
            "topic": "E", "page": 1, "difficulty": "medium"}
    variant = generate.Variant(id=0, type="short", item="$(x+1)(x+2)(x+3)(x+4)-48$",
                               answer="$(x^2+5x+5)^2-?$, which factors as $(x^2+5x+5-\\sqrt{?})(\\ldots)$",
                               solution_steps=["x"])
    assert "unfinished" in generate._reject_reason(variant, book, ["short"])


def test_a_variant_that_no_longer_factorises_is_rejected_but_a_book_one_that_does_not_is_kept():
    from app.pipeline import algebra
    assert algebra.factorable("Factorize:\n$(x+3)(x+4)(x+5)(x+6)+36$") is False
    assert algebra.factorable("Factorize:\n$(x-3)(x-4)(x+3)(x+4)-3x^2$") is True
    assert algebra.factorable("Factorize:\n$6x+18y$") is True  # a common factor is enough
    assert algebra.factorable("Solve:\n$x+1=2$") is None
    book = {"ref": "1(i)", "instruction": "Factorize:", "item": "$(x-3)(x-4)(x+3)(x+4)-3x^2$",
            "topic": "E", "page": 1, "difficulty": "medium"}

    class Writer(FakeProvider):
        def generate_json(self, task, instructions, data, schema, image=None):
            bad = {"id": 0, "type": "short", "item": "$(x-2)(x-5)(x+2)(x+5)-1x^2$",
                   "answer": "$(x^2+5x+5)(x^2+5x+7)$", "solution_steps": ["x"]}
            return {"items": [bad for _ in data["tasks"]]}
    report = {}
    with pytest.raises(ProviderError):
        generate.generate_questions(Writer(), 9, [book], {"medium": 1}, ["short"], report=report)
    assert any("whole numbers" in reason for reason in report["rejected"])


def test_a_blank_answer_is_rejected():
    book = {"ref": "1(i)", "instruction": "Factorize:", "item": "$x^2+5x+6$", "topic": "E", "page": 1,
            "difficulty": "easy"}
    variant = generate.Variant(id=0, type="short", item="$x^2+7x+12$", answer="_____", solution_steps=[])
    assert generate._reject_reason(variant, book, ["short"]) == "came with a blank answer"


def test_a_factorisation_the_writer_could_not_do_is_worked_out_by_sympy():
    from app.pipeline import algebra
    text = "Factorize the following:\n$(x^2+5x+6)(x^2+5x+4)-3$"
    answer = algebra.computed_answer(text)
    assert algebra.restates(text, answer) is True
    assert algebra.computed_answer("Factorize:\n$x^2+1$") is None
    book = {"ref": "1(i)", "instruction": "Factorize the following:", "item": "$(x^2+5x+6)(x^2+5x+4)-2$",
            "topic": "E", "page": 1, "difficulty": "medium"}

    class Writer(FakeProvider):
        def generate_json(self, task, instructions, data, schema, image=None):
            lost = {"id": 0, "type": "short", "item": "$(x^2+5x+6)(x^2+5x+4)-3$",
                    "answer": "$(x^2+5x+5)^2-...$", "solution_steps": ["x"]}
            return {"items": [lost for _ in data["tasks"]]}
    made = generate.generate_questions(Writer(), 9, [book], {"medium": 1}, ["short"])
    assert len(made) == 1 and algebra.restates(made[0]["text"], made[0]["answer"]) is True


def test_a_lone_variable_factor_has_no_brackets():
    from app.pipeline import algebra
    text = "Factorize:\n$(x^2-4x+1)(x^2-4x+2)-2$"
    answer = algebra.computed_answer(text)
    assert "(x)" not in answer and algebra.restates(text, answer) is True


def test_an_answer_that_only_copies_the_question_is_not_verified():
    from app.pipeline import algebra
    product = "Find product of\n$(a+b)(a^2-ab+b^2)$"
    assert algebra.restates(product, "$(a+b)(a^2-ab+b^2)$") is False
    assert algebra.restates(product, "$(a^2-ab+b^2)(a+b)$") is False  # still not multiplied out
    assert algebra.restates(product, "$a^3+b^3$") is True
    assert algebra.restates("Simplify\n$\\frac{x^2-1}{x-1}$", "$\\frac{x^2-1}{x-1}$") is False


def test_a_multiple_choice_question_with_two_right_options_is_never_verified():
    from app.models.schemas import Solution
    q = {"type": "mcq", "text": "Factorize:\n$x^2+3x+2$", "answer": "$(x+1)(x+2)$", "correct_option": 0,
         "options": ["$(x+1)(x+2)$", "$(x+2)(x+1)$", "$(x-1)(x-2)$", "$(x+3)(x+1)$"], "answer_values": [],
         "needs_figure": False, "pairs": [], "check_status": "verified", "check_note": ""}
    assert verify._judge(q, Solution(solvable=False))[0] == "mismatch"
    assert [status for _, status, _ in verify.algebra_corrections([q])] == ["mismatch"]


def test_a_question_mark_in_the_words_of_a_step_is_fine():
    book = {"ref": "1(i)", "instruction": "Factorize:", "item": "$x^2+5x+6$", "topic": "E", "page": 1,
            "difficulty": "easy"}
    variant = generate.Variant(id=0, type="short", item="$x^2+7x+12$", answer="$(x+3)(x+4)$",
                               solution_steps=["Which two numbers multiply to $12$? Try $3$ and $4$."])
    assert generate._reject_reason(variant, book, ["short"]) is None
    variant.solution_steps = ["$(x^2+7x)^2-?$"]
    assert "unfinished" in generate._reject_reason(variant, book, ["short"])


def test_the_book_coefficient_of_one_may_get_a_number():
    assert generate.only_values_changed("$x^4+x^2+25$", "$x^4+6x^2+25$")
    assert generate.only_values_changed("$(9x^2-4y^2)^2-(4x^2-y^2)^2$", "$(16x^2-9y^2)^2-(9x^2-4y^2)^2$")
    assert not generate.only_values_changed("$9x^2-4y^2+4$", "$25x^2-9y^2$")  # a term was dropped


def test_a_lost_neq_is_restored_only_inside_maths():
    from app.providers.base import repair_latex
    assert repair_latex("$a \neq b$") == "$a \\neq b$"
    assert repair_latex("Let $t = x^2$.\nu = 5") == "Let $t = x^2$.\nu = 5"   # a real line break
    assert repair_latex("Step 1\ne = 2.718") == "Step 1\ne = 2.718"
