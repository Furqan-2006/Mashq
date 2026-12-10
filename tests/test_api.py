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
