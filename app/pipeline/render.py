"""Build the student and answer-key PDFs with headless Chrome, without network access."""
import base64
import datetime
import html
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from ..config import APP
from ..profiles import profile_for
from .latex import delimit, delimit_question
from .verify import shuffled_right

ORIGIN = "http://mashq.invalid"
SECTIONS = {"mcq": "Multiple choice questions", "fill_blank": "Fill in the blanks",
            "matching": "Match the columns", "short": "Short questions",
            "word_problem": "Word problems", "long": "Long questions", "proof": "Proofs and derivations"}
LINES = {"mcq": 0, "fill_blank": 0, "matching": 0, "short": 4, "word_problem": 6, "long": 11, "proof": 12}
QUIZ_LINES = {"mcq": 0, "fill_blank": 0, "matching": 0, "short": 2, "word_problem": 3, "long": 5, "proof": 6}

env = Environment(loader=FileSystemLoader(APP / "templates"), autoescape=True)


def _key_answer(q: dict) -> str:
    if q["type"] == "mcq" and q["correct_option"] is not None:
        return f"({'ABCDEF'[q['correct_option']]}) {q['answer']}"
    if q["type"] == "matching":
        order = shuffled_right(q)
        return ", ".join(f"{i + 1} → ({'abcdefgh'[order.index(i)]})" for i in range(len(order)))
    return q["answer"]


def build_html(worksheet: dict, questions: list[dict], key: bool) -> str:
    profile = profile_for(worksheet["grade"])
    quiz = worksheet["mode"] == "quiz"
    sections: list[dict] = []
    number = 0
    # Shared exercise instructions, printed once above the items that follow them.
    exercises = worksheet.get("requested", {}).get("exercises", [])
    instructions = {delimit(e["instruction"].strip()) for e in exercises if e["instruction"].strip()}
    questions = [delimit_question(q) for q in questions]
    for kind, title in SECTIONS.items():
        group = []
        previous = None
        matching_type = [q for q in questions if q["type"] == kind]
        # Items of one exercise sit together, keeping their order otherwise.
        order = list(dict.fromkeys(q["text"].split("\n")[0] for q in matching_type))
        for q in sorted(matching_type, key=lambda q: order.index(q["text"].split("\n")[0])):
            number += 1
            first, _, rest = q["text"].partition("\n")
            heading, body = None, q["text"]
            if first in instructions and rest:
                heading, body = (None if first == previous else first), rest
            previous = first
            image = None
            if q["image_path"] and Path(q["image_path"]).is_file():
                encoded = base64.b64encode(Path(q["image_path"]).read_bytes()).decode()
                image = f"data:image/jpeg;base64,{encoded}"
            rows = []
            if kind == "matching":
                rights = [q["pairs"][i]["right"] for i in shuffled_right(q)]
                rows = [(p["left"], r) for p, r in zip(q["pairs"], rights)]
            lines = (QUIZ_LINES if quiz else LINES)[kind]
            group.append({**q, "number": number, "image": image, "rows": rows, "heading": heading, "text": body,
                          "key_answer": _key_answer(q), "lines": round(lines * profile["working_space"])})
        if group:
            sections.append({"title": title, "questions": group})
    return env.get_template("document.html").render(
        title=worksheet["title"], grade=worksheet["grade"], mode=worksheet["mode"],
        minutes=worksheet["estimated_minutes"], total_marks=sum(q["marks"] for q in questions),
        sections=sections, profile=profile, key=key)


def render_pdf(document: str, title: str) -> bytes:
    from playwright.sync_api import sync_playwright

    katex = APP / "static" / "katex"

    def route(request_route):
        url = request_route.request.url
        path = url.removeprefix(ORIGIN)
        if url == f"{ORIGIN}/document":
            return request_route.fulfill(body=document, content_type="text/html; charset=utf-8")
        if path == "/math.js":
            return request_route.fulfill(path=APP / "static" / "math.js", content_type="text/javascript")
        if url.startswith(f"{ORIGIN}/katex/"):
            file = (katex / path.removeprefix("/katex/")).resolve()
            if file.is_relative_to(katex.resolve()) and file.is_file():
                types = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}
                return request_route.fulfill(path=file, content_type=types.get(file.suffix))
        return request_route.abort()

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except Exception:
            browser = p.chromium.launch()  # Playwright's own Chromium, if installed
        try:
            context = browser.new_context()
            context.route("**/*", route)
            page = context.new_page()
            page.goto(f"{ORIGIN}/document")
            page.wait_for_selector("body[data-ready='1']", timeout=30000)
            small = "font-size:8px;width:100%;padding:0 16mm;font-family:sans-serif;"
            return page.pdf(
                format="A4", display_header_footer=True,
                header_template=f"<div style='{small}text-align:right'>{html.escape(title)}</div>",
                footer_template=f"<div style='{small}text-align:center'>Page <span class='pageNumber'></span>"
                                " of <span class='totalPages'></span></div>",
                margin={"top": "18mm", "bottom": "18mm", "left": "16mm", "right": "16mm"})
        finally:
            browser.close()


def filename(worksheet: dict, key: bool) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", worksheet["title"].lower()).strip("-")[:50] or "maths"
    today = datetime.date.today().isoformat()
    return f"grade{worksheet['grade']}-{slug}-{worksheet['mode']}-{today}{'-key' if key else ''}.pdf"
