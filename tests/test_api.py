from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def upload(client, data, name="page.png"):
    return client.post("/api/sources", files=[("files", (name, data))])


def make_worksheet(client, png, **changes):
    source = upload(client, png).json()["sources"][0]
    page = client.post(f"/api/sources/{source['id']}/extract", json={"page": 1}).json()
    body = {"grade": 9, "counts": {"easy": 3, "medium": 2, "hard": 1}, "types": ["mcq", "short"],
            "topics": [{"page_id": page["id"], "index": 0}], **changes}
    response = client.post("/api/worksheets", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_count_and_mix_match_the_request(client, png):
    questions = make_worksheet(client, png, counts={"easy": 2, "medium": 2, "hard": 2})["questions"]
    assert len(questions) == 6
    assert all(q["text"].startswith("Solve the following equation.") for q in questions)
    assert {q["type"] for q in questions} <= {"mcq", "short"}


def test_review_flow(client, png):
    worksheet = make_worksheet(client, png, grade=3, types=["mcq", "short"])
    url = f"/api/worksheets/{worksheet['id']}"
    for checked in client.post(f"{url}/verify").json()["questions"]:
        assert checked["check_status"] == "verified", checked
    assert client.get(f"{url}/pdf").status_code == 409

    first = next(q for q in worksheet["questions"] if q["type"] == "short")
    client.patch(f"/api/questions/{first['id']}", json={"approved": True})
    edited = client.patch(f"/api/questions/{first['id']}", json={"answer": "x = 999"}).json()
    assert edited["check_status"] == "unchecked" and not edited["approved"]
    assert client.post(f"/api/questions/{first['id']}/verify").json()["check_status"] == "mismatch"

    new = client.post(f"/api/questions/{first['id']}/regenerate").json()
    assert new["text"] != first["text"] and new["type"] == first["type"]
    page_id = worksheet["pages"][0][0]
    box = {"page_id": page_id, "x": 0.1, "y": 0.1, "width": 0.5, "height": 0.5}
    assert client.post(f"/api/questions/{first['id']}/image", json=box).json()["has_image"]
    assert client.delete(f"/api/questions/{first['id']}").status_code == 200
    assert len(client.get(url).json()["questions"]) == len(worksheet["questions"]) - 1
    assert client.get("/api/worksheets").json()["worksheets"][0]["id"] == worksheet["id"]


@pytest.mark.parametrize("mode", ["worksheet", "quiz"])
def test_pdfs(client, png, mode):
    worksheet = make_worksheet(client, png, mode=mode, title="Algebra")
    for q in worksheet["questions"]:
        client.patch(f"/api/questions/{q['id']}", json={"approved": True})
    for kind, suffix in (("student", ".pdf"), ("key", "-key.pdf")):
        response = client.get(f"/api/worksheets/{worksheet['id']}/pdf?kind={kind}")
        assert response.status_code == 200, response.text
        assert f"grade9-algebra-{mode}-" in response.headers["content-disposition"]
        assert suffix in response.headers["content-disposition"]
        with pymupdf.open(stream=response.content, filetype="pdf") as doc:
            text = "".join(page.get_text() for page in doc)
            assert abs(doc[0].rect.width - 595) < 2
        assert "Solve" in text and "$" not in text  # maths was typeset
        assert ("Answer:" in text) == (kind == "key")


def test_bad_uploads_are_refused(client):
    assert upload(client, b"MZ not a pdf", "book.pdf").status_code == 400
    assert upload(client, b"%PDF-1.7 broken").status_code == 400


def test_multipage_pdf(client):
    doc = pymupdf.open()
    for n in range(3):
        doc.new_page().insert_text((72, 72), f"page {n + 1}")
    source = upload(client, doc.tobytes(), "../../book.pdf").json()["sources"][0]
    assert source["page_count"] == 3 and source["filename"] == "book.pdf"
    assert client.post(f"/api/sources/{source['id']}/extract", json={"page": 2}).json()["number"] == 2
    assert client.post(f"/api/sources/{source['id']}/extract", json={"page": 4}).status_code == 404


def test_cross_site_and_rebinding_requests_are_blocked(settings, client):
    assert client.post("/api/estimate", json={}, headers={"X-Mashq": ""}).status_code == 403
    assert client.get("/api/config", headers={"Host": "evil.example"}).status_code == 403


def test_token_is_required_when_set(settings):
    settings.token = "secret"
    client = TestClient(create_app(settings))
    assert client.get("/api/config").status_code == 401
    assert client.get("/api/config", headers={"X-Mashq-Token": "secret"}).status_code == 200


def test_oversized_upload_is_refused_and_cleaned_up(settings, png):
    settings.max_upload_bytes = 100
    client = TestClient(create_app(settings), base_url="http://localhost", headers={"X-Mashq": "1"})
    assert upload(client, png).status_code == 413
    assert list((settings.data_dir / "uploads").iterdir()) == []


def test_pages_can_be_read_in_parallel(client):
    doc = pymupdf.open()
    for n in range(12):
        doc.new_page().insert_text((72, 72), f"page {n + 1}")
    source = upload(client, doc.tobytes(), "book.pdf").json()["sources"][0]
    url = f"/api/sources/{source['id']}"
    numbers = [n for n in range(1, 13) for _ in range(2)]  # the same page twice at once
    with ThreadPoolExecutor(6) as pool:
        codes = list(pool.map(lambda n: client.post(f"{url}/extract", json={"page": n}).status_code, numbers))
        thumbs = list(pool.map(lambda n: client.get(f"{url}/pages/{n}/thumbnail").status_code, numbers))
    assert set(codes) == set(thumbs) == {200}
    assert len(client.get(f"{url}/pages").json()["pages"]) == 12


def test_sheets_in_a_set_differ(client, png):
    first = make_worksheet(client, png, title="Algebra", counts={"easy": 2, "medium": 1, "hard": 0})
    second = client.post(f"/api/worksheets/{first['id']}/variant").json()
    third = client.post(f"/api/worksheets/{second['id']}/variant").json()
    sheets = [client.get(f"/api/worksheets/{w['id']}").json() for w in (first, second, third)]
    assert [s["title"] for s in sheets] == [f"Algebra (Set {x})" for x in "ABC"]
    assert all([m["label"] for m in s["set"]] == ["A", "B", "C"] for s in sheets)
    texts = [q["text"] for s in sheets for q in s["questions"]]
    assert len(texts) == 9 == len(set(texts))
    # The second sheet starts with exercises the first one did not use.
    assert not {q["topic"] for q in sheets[0]["questions"]} & {q["topic"] for q in sheets[1]["questions"]}


def test_preview_shows_the_pages(client, png):
    worksheet = make_worksheet(client, png)
    url = f"/api/worksheets/{worksheet['id']}/preview"
    draft = client.get(url).json()
    assert draft["draft"] and draft["shown"] == 6 and draft["pages"][0].startswith("data:image/png;base64,")
    client.patch(f"/api/questions/{worksheet['questions'][0]['id']}", json={"approved": True})
    approved = client.get(f"{url}?kind=key").json()
    assert not approved["draft"] and approved["shown"] == 1


def test_status_and_config_describe_the_setup(client):
    status = client.get("/api/status").json()
    assert status["provider"] == "fake" and status["problems"] == []
    config = client.get("/api/config").json()
    assert config["parallel_pages"] == 3 and config["limits"]["pages_per_read"] == 30
    assert not config["key_missing"]


def test_the_warning_about_missing_models_covers_every_kind_of_setup(settings):
    from app import status
    from app.config import Settings
    none = Settings(data_dir=settings.data_dir, provider="gemini", api_key="", models={}, host="x", port=0, token="")
    assert len(status.setup(none)["problems"]) == 2  # nothing can read or write
    pool = {"api_key": "k", "pools": {"read": ("a",), "write": ("b",), "check": ("c",)}}
    from dataclasses import replace
    assert status.setup(replace(none, openrouter=pool))["problems"] == []  # a pool alone is enough
    assert status.setup(replace(none, openrouter=pool))["readers"] == ["a (OpenRouter)"]


def test_the_local_model_is_read_first_in_hybrid_mode_and_one_page_at_a_time(settings):
    from dataclasses import replace
    from app import status
    local = {"base_url": "http://localhost:9/v1", "api_key": "x", "read_model": "m", "model": "m"}
    hybrid = replace(settings, provider="hybrid", local=local, api_key="g", models={"read": ("g1",), "write": ("g1",), "check": ("g1",)})
    assert status.parallel_pages(hybrid) == 1
    setup = status.setup(hybrid)
    assert setup["readers"][0] == "m on this computer"
    assert setup["local"]["reachable"] is False and "ollama serve" in setup["problems"][0]


def test_a_big_reading_job_is_flagged_with_a_smaller_suggestion(settings, client):
    from dataclasses import replace
    from app import status
    assert client.post("/api/plan/read", json={"pages": 30}).json()["ok"]  # the cloud is quick
    local = {"base_url": "http://localhost:9/v1", "api_key": "x", "read_model": "m", "model": "m"}
    slow = replace(settings, provider="hybrid", local=local)
    from app.models.db import Database
    db = Database(settings.data_dir / "plan.db")
    small, big = status.plan_reading(db, slow, 3), status.plan_reading(db, slow, 30)
    assert small["ok"] and small["where"] == "local"
    assert not big["ok"] and 1 <= big["fit"] < 30 and "quicker" in big["message"] and big["minutes"] > 10


def test_a_sheet_is_checked_against_the_exercises_before_any_model_is_asked(client, png):
    source = upload(client, png).json()["sources"][0]
    page = client.post(f"/api/sources/{source['id']}/extract", json={"page": 1}).json()
    body = {"grade": 9, "counts": {"easy": 30, "medium": 0, "hard": 0}, "types": ["short"],
            "topics": [{"page_id": page["id"], "index": 0}]}
    plan = client.post("/api/plan/worksheet", json=body).json()
    assert any("big sheet" in w for w in plan["warnings"])


def test_a_failed_model_call_says_what_to_do_and_whether_to_retry(settings, png):
    from app.providers import ProviderError

    class Busy:
        def generate_json(self, *args, **kwargs):
            raise ProviderError("No provider could answer. api.groq.com asks to wait 26 seconds | openrouter.ai could not be reached (ReadTimeout)")

    client = TestClient(create_app(settings, provider=Busy()), base_url="http://localhost", headers={"X-Mashq": "1"})
    source = upload(client, png).json()["sources"][0]
    response = client.post(f"/api/sources/{source['id']}/extract", json={"page": 1})
    body = response.json()
    assert response.status_code == 502 and body["retry"] and body["kind"] == "busy" and body["wait"] == 45
    assert body["detail"].startswith("Reading the page failed.") and "Wait a minute" in body["detail"]


def test_missing_questions_are_written_later_without_losing_the_rest(client, png):
    sheet = make_worksheet(client, png, counts={"easy": 4, "medium": 0, "hard": 0}, types=["short"])
    gone = sheet["questions"][0]["id"]
    client.delete(f"/api/questions/{gone}")
    filled = client.post(f"/api/worksheets/{sheet['id']}/fill").json()
    assert len(filled["questions"]) == 4 and filled["report"]["asked"] == 1
    again = client.post(f"/api/worksheets/{sheet['id']}/fill").json()
    assert len(again["questions"]) == 4 and again["report"]["asked"] == 0


def test_filling_goes_by_the_total_not_by_difficulty(client, png):
    sheet = make_worksheet(client, png, counts={"easy": 2, "medium": 2, "hard": 2}, types=["short"])
    assert len(sheet["questions"]) == 6
    for q in sheet["questions"][:2]:
        client.delete(f"/api/questions/{q['id']}")
    filled = client.post(f"/api/worksheets/{sheet['id']}/fill").json()
    assert len(filled["questions"]) == 6 and filled["report"]["asked"] == 2


def test_filling_a_set_sheet_does_not_repeat_the_other_sheets(client, png, monkeypatch):
    from app.pipeline import generate
    first = make_worksheet(client, png, counts={"easy": 2, "medium": 2, "hard": 2}, types=["short"])
    second = client.post(f"/api/worksheets/{first['id']}/variant").json()
    for q in second["questions"][:2]:
        client.delete(f"/api/questions/{q['id']}")
    real, seen = generate.generate_questions, {}
    def spy(*args, **kwargs):
        seen["earlier"] = kwargs.get("earlier")
        return real(*args, **kwargs)
    monkeypatch.setattr(generate, "generate_questions", spy)
    client.post(f"/api/worksheets/{second['id']}/fill")
    assert {q["text"] for q in seen["earlier"]} == {q["text"] for q in first["questions"]}


def test_a_missing_chrome_is_reported_on_the_status_page(client, monkeypatch):
    from app import status
    monkeypatch.setattr(status, "has_chrome", lambda: False)
    problems = client.get("/api/status").json()["problems"]
    assert any("Chrome" in p for p in problems)


def test_regenerating_does_not_repeat_another_sheet_of_the_set(client, png, monkeypatch):
    from app.pipeline import generate
    first = make_worksheet(client, png, counts={"easy": 2, "medium": 2, "hard": 2}, types=["short"])
    second = client.post(f"/api/worksheets/{first['id']}/variant").json()
    real, seen = generate.generate_questions, {}
    def spy(*args, **kwargs):
        seen["earlier"] = kwargs.get("earlier")
        return real(*args, **kwargs)
    monkeypatch.setattr(generate, "generate_questions", spy)
    client.post(f"/api/questions/{second['questions'][0]['id']}/regenerate")
    assert {q["text"] for q in seen["earlier"]} == {q["text"] for q in first["questions"]}
