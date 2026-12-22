import base64
import logging
import hashlib
import sqlite3
import tempfile
import threading
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import time

from ..models import schemas
from ..pipeline import estimate, extract, generate, ingest, latex, render, verify
from .. import status
from ..providers import last_used
from ..profiles import all_bands

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api")
variant_lock = threading.Lock()  # one new set label at a time
render_lock = threading.Lock()  # one headless browser at a time


def _state(request: Request):
    return request.app.state


def _need(row: dict | None, what: str) -> dict:
    if row is None:
        raise HTTPException(404, f"{what} not found")
    return row


def _page_out(page: dict) -> dict:
    data = page["extracted"] or {}
    return {"id": page["id"], "source_id": page["source_id"], "number": page["number"],
            "status": page["status"], "error": page["error"],
            "read_by": data.get("read_by", ""), "seconds": data.get("seconds"),
            "weak_reader": status.is_weak_reader(data.get("read_by", "")),
            "topics": data.get("topics", []), "unreadable": data.get("unreadable", [])}


def _question_out(q: dict) -> dict:
    out = {k: v for k, v in latex.delimit_question(q).items() if k != "image_path"}
    out["has_image"] = bool(q["image_path"])
    return out


@router.get("/config")
def config(request: Request):
    state = _state(request)
    settings = state.settings
    setup = status.setup(settings)
    return {"bands": all_bands(), "provider": settings.provider, "models": settings.models,
            "key_missing": bool(setup["problems"]) and settings.provider != "fake",
            "parallel_pages": status.parallel_pages(settings),
            "limits": {"pages_per_read": status.MAX_PAGES_PER_READ, "questions": status.MAX_QUESTIONS,
                       "big_sheet": status.BIG_SHEET, "sheets": status.MAX_SHEETS,
                       "upload_mb": settings.max_upload_bytes // 1024 // 1024, "pages_per_file": settings.max_pages}}


@router.get("/status")
def get_status(request: Request):
    state = _state(request)
    out = status.setup(state.settings)
    out["seconds_per_page"] = status.reading_speed(state.db, state.settings)
    return out


class _Pages(BaseModel):
    pages: int = Field(ge=1, le=600)


@router.post("/plan/read")
def plan_read(request: Request, body: _Pages):
    """Will reading this many pages be comfortable? The client asks the teacher when it is not."""
    state = _state(request)
    return status.plan_reading(state.db, state.settings, body.pages)


@router.post("/plan/worksheet")
def plan_worksheet(request: Request, body: schemas.WorksheetRequest):
    """Can this sheet be written from the chosen topics? Reads the page text only; no model is called."""
    state = _state(request)
    content = _content_for(state, body)
    types = [t for t in dict.fromkeys(body.types)]
    found = generate.count_exercises(content, types)
    asked = body.counts.total()
    warnings, ok = [], True
    if not found["usable"] and not found["unclear"]:
        ok = False
        warnings.append("The chosen topics have no exercise questions for the types you ticked. "
                        "Choose topics from an exercise section, or tick more question types.")
    elif found["usable"] and asked > found["usable"] and not found["unclear"]:
        warnings.append(f"You asked for {asked} questions but these topics have {found['usable']} exercise items. "
                        "Some items will come up more than once, with different numbers. "
                        "Choose more pages for more variety.")
    if asked > status.BIG_SHEET:
        warnings.append(f"{asked} questions is a big sheet. It takes longer and is more likely to hit model limits. "
                        f"Two sheets of {asked // 2} are more reliable (use 'Different sheets').")
    return {"ok": ok, "warnings": warnings, **found}


@router.post("/estimate")
def estimate_time(body: schemas.EstimateRequest):
    return {"minutes": estimate.estimate_request(body.grade, body.counts.model_dump(), body.types)}


def _receive(item: UploadFile, folder: Path, limit: int, max_pages: int) -> dict:
    """Copy an upload to a temporary file in chunks, then validate it."""
    digest, size, head = hashlib.sha256(), 0, b""
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as out:
        temp = Path(out.name)
        try:
            while chunk := item.file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"Each file must be {limit // 1024 // 1024} MB or smaller.")
                head = head or chunk[:16]
                digest.update(chunk)
                out.write(chunk)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        kind = ingest.sniff(head)
        count = ingest.page_count(temp, kind, max_pages)
    except ingest.BadUpload as exc:
        temp.unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from exc
    return {"filename": Path(item.filename or "upload").name[:150], "temp": temp,
            "file_hash": digest.hexdigest(), "kind": kind, "page_count": count}


@router.post("/sources")
def upload(request: Request, files: list[UploadFile]):
    state = _state(request)
    if len(files) > 20:
        raise HTTPException(400, "Upload at most 20 files at a time.")
    folder = state.settings.data_dir / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    received = []
    sources = []
    try:
        for item in files:
            received.append(_receive(item, folder, state.settings.max_upload_bytes, state.settings.max_pages))
        for new in received:
            existing = state.db.one("SELECT * FROM sources WHERE file_hash = ?", new["file_hash"])
            if existing is None:
                path = folder / f"{new['file_hash']}.{new['kind']}"  # never the client's file name
                new["temp"].replace(path)
                source_id = state.db.insert(
                    "sources", path=str(path),
                    **{k: new[k] for k in ("filename", "file_hash", "kind", "page_count")})
                existing = state.db.one("SELECT * FROM sources WHERE id = ?", source_id)
            sources.append({k: existing[k] for k in ("id", "filename", "page_count", "kind")})
    finally:
        for new in received:
            new["temp"].unlink(missing_ok=True)
    return {"sources": sources}


def _source_page(state, source: dict, number: int) -> dict:
    """Get or create the page record, rendering its image on first use."""
    if not 1 <= number <= source["page_count"]:
        raise HTTPException(404, "Page not found")
    sql = "SELECT * FROM pages WHERE source_id = ? AND number = ?"
    page = state.db.one(sql, source["id"], number)
    if page and page["image_path"] and Path(page["image_path"]).is_file():
        return page
    try:
        image = ingest.render_page(source["path"], source["kind"], number)
    except Exception as exc:
        raise HTTPException(422, f"Page {number} could not be rendered.") from exc
    folder = state.settings.data_dir / "pages"
    folder.mkdir(parents=True, exist_ok=True)
    image_hash = ingest.digest(image)
    path = folder / f"{image_hash}.jpg"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
        out.write(image)
    Path(out.name).replace(path)  # readers never see a half-written file
    if page:
        state.db.update("pages", page["id"], image_path=str(path), image_hash=image_hash)
    else:
        try:
            state.db.insert("pages", source_id=source["id"], number=number,
                            image_path=str(path), image_hash=image_hash)
        except sqlite3.IntegrityError:
            pass  # another request created it first
    return state.db.one(sql, source["id"], number)


@router.get("/sources/{source_id}/pages/{number}/thumbnail")
def thumbnail(request: Request, source_id: int, number: int):
    source = _need(_state(request).db.one("SELECT * FROM sources WHERE id = ?", source_id), "File")
    if not 1 <= number <= source["page_count"]:
        raise HTTPException(404, "Page not found")
    return Response(ingest.render_page(source["path"], source["kind"], number, thumbnail=True),
                    media_type="image/jpeg")


@router.post("/sources/{source_id}/extract")
def extract_one(request: Request, source_id: int, body: schemas.ExtractRequest):
    """Extract one page per request, so the client can show progress."""
    state = _state(request)
    source = _need(state.db.one("SELECT * FROM sources WHERE id = ?", source_id), "File")
    page = _source_page(state, source, body.page)
    if page["status"] == "done" and not body.force:
        return _page_out(page)
    cached = None
    if not body.force:
        cached = state.db.one("SELECT extracted FROM pages WHERE image_hash = ? AND status = 'done'",
                              page["image_hash"])
    try:
        if cached:
            result = cached["extracted"]
        else:
            started = time.monotonic()
            result = extract.extract_page(state.provider, Path(page["image_path"]).read_bytes()).model_dump()
            result.update(read_by=last_used(), seconds=round(time.monotonic() - started))
    except Exception as exc:
        state.db.update("pages", page["id"], status="error", error=str(exc)[:500])
        raise
    state.db.update("pages", page["id"], extracted=result, status="done", error=None)
    return _page_out(state.db.one("SELECT * FROM pages WHERE id = ?", page["id"]))


@router.get("/sources/{source_id}/pages")
def pages(request: Request, source_id: int):
    rows = _state(request).db.all("SELECT * FROM pages WHERE source_id = ? ORDER BY number", source_id)
    return {"pages": [_page_out(p) for p in rows]}


@router.patch("/pages/{page_id}")
def patch_page(request: Request, page_id: int, body: schemas.PagePatch):
    db = _state(request).db
    page = _need(db.one("SELECT * FROM pages WHERE id = ?", page_id), "Page")
    data = page["extracted"] or {"unreadable": []}
    data["topics"] = [t.model_dump() for t in body.topics]
    db.update("pages", page_id, extracted=data, status="done")
    return _page_out(db.one("SELECT * FROM pages WHERE id = ?", page_id))


@router.get("/pages/{page_id}/image")
def page_image(request: Request, page_id: int):
    page = _need(_state(request).db.one("SELECT * FROM pages WHERE id = ?", page_id), "Page")
    return FileResponse(page["image_path"], media_type="image/jpeg")


def _worksheet(db, worksheet_id: int) -> dict:
    return _need(db.one("SELECT * FROM worksheets WHERE id = ?", worksheet_id), "Worksheet")


def _questions(db, worksheet_id: int) -> list[dict]:
    return db.all("SELECT * FROM questions WHERE worksheet_id = ? ORDER BY id", worksheet_id)


def _refresh_estimate(db, worksheet_id: int) -> None:
    worksheet = _worksheet(db, worksheet_id)
    minutes = estimate.estimate_questions(worksheet["grade"], _questions(db, worksheet_id))
    db.update("worksheets", worksheet_id, estimated_minutes=minutes)


def _set_members(db, worksheet: dict) -> list[dict]:
    """The sheets generated together with this one, including itself."""
    set_id = worksheet["requested"].get("set")
    if not set_id:
        return [worksheet]
    return [w for w in db.all("SELECT * FROM worksheets ORDER BY id") if w["requested"].get("set") == set_id]


def _worksheet_out(db, worksheet_id: int) -> dict:
    worksheet = _worksheet(db, worksheet_id)
    out = {k: v for k, v in worksheet.items() if k != "content"}
    out["questions"] = [_question_out(q) for q in _questions(db, worksheet_id)]
    out["pages"] = sorted({(c["page_id"], c["page"]) for c in worksheet["content"]})
    out["set"] = [{"id": w["id"], "label": w["requested"].get("label", "A")} for w in _set_members(db, worksheet)]
    return out


@router.get("/worksheets")
def history(request: Request):
    return {"worksheets": _state(request).db.all(
        "SELECT w.id, w.title, w.mode, w.grade, w.estimated_minutes, w.created, "
        "COUNT(q.id) AS questions, COALESCE(SUM(q.approved), 0) AS approved_count "
        "FROM worksheets w LEFT JOIN questions q ON q.worksheet_id = w.id "
        "GROUP BY w.id ORDER BY w.id DESC")}


def _content_for(state, body) -> list[dict]:
    content = []
    for ref in body.topics:
        page = _need(state.db.one("SELECT * FROM pages WHERE id = ?", ref.page_id), "Page")
        topics = (page["extracted"] or {}).get("topics", [])
        if ref.index >= len(topics):
            raise HTTPException(404, "Topic not found")
        content.append({**topics[ref.index], "page": page["number"], "page_id": page["id"]})
    return content


def _with_report(out: dict, asked: int, made: int, report: dict) -> dict:
    out["shortfall"] = asked - made
    out["report"] = {"asked": asked, "made": made, "rejected": report.get("rejected", {})}
    return out


@router.post("/worksheets")
def create_worksheet(request: Request, body: schemas.WorksheetRequest):
    state = _state(request)
    profile_types = next(b["types"] for b in all_bands() if body.grade in b["grades"])
    types = [t for t in dict.fromkeys(body.types) if t in profile_types]
    if not types:
        raise HTTPException(400, "None of the chosen question types are allowed for this grade.")
    if not 1 <= body.counts.total() <= 40:
        raise HTTPException(400, "Ask for between 1 and 40 questions.")
    content = _content_for(state, body)
    counts = body.counts.model_dump()
    exercises = generate.list_exercises(state.provider, content)
    report: dict = {}
    records = generate.generate_questions(state.provider, body.grade, exercises, counts, types, report=report)
    title = body.title.strip() or content[0]["title"][:120]
    worksheet_id = state.db.insert(
        "worksheets", title=title, mode=body.mode, grade=body.grade,
        requested={"counts": counts, "types": types, "exercises": exercises}, content=content)
    for record in records:
        state.db.insert("questions", worksheet_id=worksheet_id, **record)
    _refresh_estimate(state.db, worksheet_id)
    return _with_report(_worksheet_out(state.db, worksheet_id), body.counts.total(), len(records), report)


@router.post("/worksheets/{worksheet_id}/variant")
def create_variant(request: Request, worksheet_id: int):
    """Another sheet with the same settings but different questions."""
    state = _state(request)
    source = _worksheet(state.db, worksheet_id)
    members = _set_members(state.db, source)
    if len(members) >= 10:
        raise HTTPException(400, "A set can have at most 10 sheets.")
    settings = dict(source["requested"])
    exercises = settings.get("exercises") or generate.list_exercises(state.provider, source["content"])
    set_id = settings.get("set") or source["id"]
    base = settings.get("base_title") or source["title"]
    earlier = [q for w in members for q in _questions(state.db, w["id"])]
    report: dict = {}
    # Writing takes minutes, so it runs outside the lock. Only choosing the letter and saving are locked,
    # so two sheets asked for at once never get the same letter.
    records = generate.generate_questions(state.provider, source["grade"], exercises, settings["counts"],
                                          settings["types"], earlier=earlier, report=report)
    settings.update(exercises=exercises, set=set_id, base_title=base)
    with variant_lock:
        source = _worksheet(state.db, worksheet_id)
        labels = {w["requested"].get("label", "A") for w in _set_members(state.db, source)}
        free = [letter for letter in "ABCDEFGHIJ" if letter not in labels]
        if not free:
            raise HTTPException(400, "A set can have at most 10 sheets.")
        if not source["requested"].get("set"):  # the first sheet becomes Set A
            state.db.update("worksheets", source["id"], title=f"{base} (Set A)",
                            requested={**settings, "label": "A"})
        new_id = state.db.insert(
            "worksheets", title=f"{base} (Set {free[0]})", mode=source["mode"], grade=source["grade"],
            requested={**settings, "label": free[0]}, content=source["content"])
    for record in records:
        state.db.insert("questions", worksheet_id=new_id, **record)
    _refresh_estimate(state.db, new_id)
    return _with_report(_worksheet_out(state.db, new_id), sum(settings["counts"].values()), len(records), report)


@router.post("/worksheets/{worksheet_id}/fill")
def fill_missing(request: Request, worksheet_id: int):
    """Write the questions that did not come back the first time, keeping the ones already there."""
    state = _state(request)
    sheet = _worksheet(state.db, worksheet_id)
    existing = _questions(state.db, worksheet_id)
    wanted = sheet["requested"]["counts"]
    # A question's level is its exercise's, which may differ from the level asked for, so go by the total.
    need = sum(wanted.values()) - len(existing)
    missing = {level: max(0, wanted.get(level, 0) - sum(q["difficulty"] == level for q in existing))
               for level in ("easy", "medium", "hard")}
    for level in ("hard", "medium", "easy"):  # too many gaps: drop the hardest first
        while sum(missing.values()) > max(need, 0) and missing[level]:
            missing[level] -= 1
    for level in ("medium", "easy", "hard") * 40:  # too few: top up from the levels asked for most
        if sum(missing.values()) >= need:
            break
        missing[level] += 1
    if not any(missing.values()):
        return _with_report(_worksheet_out(state.db, worksheet_id), 0, 0, {})
    exercises = sheet["requested"].get("exercises") or generate.list_exercises(state.provider, sheet["content"])
    report: dict = {}
    records = generate.generate_questions(state.provider, sheet["grade"], exercises, missing,
                                          sheet["requested"]["types"], avoid=[q["text"] for q in existing],
                                          earlier=[q for w in _set_members(state.db, sheet) if w["id"] != worksheet_id
                                                   for q in _questions(state.db, w["id"])],
                                          report=report)
    for record in records:
        state.db.insert("questions", worksheet_id=worksheet_id, **record)
    _refresh_estimate(state.db, worksheet_id)
    return _with_report(_worksheet_out(state.db, worksheet_id), sum(missing.values()), len(records), report)


@router.get("/worksheets/{worksheet_id}")
def get_worksheet(request: Request, worksheet_id: int):
    return _worksheet_out(_state(request).db, worksheet_id)


@router.delete("/worksheets/{worksheet_id}")
def delete_worksheet(request: Request, worksheet_id: int):
    db = _state(request).db
    _worksheet(db, worksheet_id)
    db.delete("worksheets", worksheet_id)
    return {"ok": True}


def _question(db, question_id: int) -> dict:
    return _need(db.one("SELECT * FROM questions WHERE id = ?", question_id), "Question")


@router.post("/worksheets/{worksheet_id}/verify")
def verify_worksheet(request: Request, worksheet_id: int):
    """Check all unchecked questions with a single model request."""
    state = _state(request)
    _worksheet(state.db, worksheet_id)
    # Factorisations are re-judged by SymPy every time, so an old wrong "verified" cannot stay.
    for question, status, note in verify.algebra_corrections(_questions(state.db, worksheet_id)):
        state.db.update("questions", question["id"], check_status=status, check_note=note[:600])
    pending = [q for q in _questions(state.db, worksheet_id) if q["check_status"] == "unchecked"]
    if pending:
        for question, result in zip(pending, verify.verify_questions(state.provider, pending)):
            if result:
                status, note = result
                state.db.update("questions", question["id"], check_status=status, check_note=note[:600])
    return _worksheet_out(state.db, worksheet_id)


@router.post("/questions/{question_id}/verify")
def verify_one(request: Request, question_id: int):
    state = _state(request)
    status, note = verify.verify_question(state.provider, _question(state.db, question_id))
    state.db.update("questions", question_id, check_status=status, check_note=note[:600])
    return _question_out(_question(state.db, question_id))


@router.patch("/questions/{question_id}")
def patch_question(request: Request, question_id: int, body: schemas.QuestionPatch):
    db = _state(request).db
    question = _question(db, question_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if changes.pop("remove_image", False):
        changes["image_path"] = None
    merged = {**question, **changes}
    if question["type"] == "mcq":
        index = merged["correct_option"]
        if len(merged["options"]) < 2 or index is None or not 0 <= index < len(merged["options"]):
            raise HTTPException(400, "Choose which option is correct.")
        changes["answer"] = merged["options"][index]
        merged["answer"] = changes["answer"]
    if question["type"] == "matching" and len(merged["pairs"]) < 2:
        raise HTTPException(400, "A matching question needs at least two pairs.")
    edited = any(merged[k] != question[k] for k in ("text", "options", "correct_option", "pairs", "answer"))
    if edited:
        # The old check no longer applies.
        changes.update(answer_values=[], check_status="unchecked", check_note="Edited by you.")
        if "approved" not in changes:
            changes["approved"] = False
    db.update("questions", question_id, **changes)
    _refresh_estimate(db, question["worksheet_id"])
    return _question_out(_question(db, question_id))


@router.delete("/questions/{question_id}")
def delete_question(request: Request, question_id: int):
    db = _state(request).db
    question = _question(db, question_id)
    db.delete("questions", question_id)
    _refresh_estimate(db, question["worksheet_id"])
    return {"ok": True}


@router.post("/questions/{question_id}/regenerate")
def regenerate(request: Request, question_id: int):
    state = _state(request)
    question = _question(state.db, question_id)
    worksheet = _worksheet(state.db, question["worksheet_id"])
    avoid = [q["text"] for q in _questions(state.db, worksheet["id"])]
    exercises = worksheet["requested"].get("exercises") or generate.list_exercises(
        state.provider, worksheet["content"])
    types = worksheet["requested"]["types"] if question["type"] == "matching" else [question["type"]]
    others = [q for w in _set_members(state.db, worksheet) if w["id"] != worksheet["id"]
              for q in _questions(state.db, w["id"])]  # never repeat a question from another sheet of the set
    record = generate.generate_questions(
        state.provider, worksheet["grade"], exercises, {question["difficulty"]: 1},
        types, avoid, earlier=others)[0]
    state.db.update("questions", question_id, **record, check_status="unchecked", check_note="",
                    approved=False, image_path=None)
    _refresh_estimate(state.db, worksheet["id"])
    return _question_out(_question(state.db, question_id))


@router.post("/questions/{question_id}/image")
def attach_image(request: Request, question_id: int, body: schemas.CropRequest):
    state = _state(request)
    _question(state.db, question_id)
    page = _need(state.db.one("SELECT * FROM pages WHERE id = ?", body.page_id), "Page")
    try:
        image = ingest.crop(page["image_path"], body.x, body.y, body.width, body.height)
    except ingest.BadUpload as exc:
        raise HTTPException(400, str(exc)) from exc
    folder = state.settings.data_dir / "figures"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{ingest.digest(image)}.jpg"
    path.write_bytes(image)
    state.db.update("questions", question_id, image_path=str(path))
    return _question_out(_question(state.db, question_id))


@router.get("/questions/{question_id}/image")
def question_image(request: Request, question_id: int):
    question = _question(_state(request).db, question_id)
    if not question["image_path"]:
        raise HTTPException(404, "No image")
    return FileResponse(question["image_path"], media_type="image/jpeg")


def _build_pdf(worksheet: dict, questions: list[dict], key: bool) -> bytes:
    worksheet = {**worksheet, "estimated_minutes": estimate.estimate_questions(worksheet["grade"], questions)}
    with render_lock:
        try:
            return render.render_pdf(render.build_html(worksheet, questions, key), worksheet["title"])
        except Exception as exc:
            log.exception("PDF rendering failed")
            raise HTTPException(500, f"Could not make the PDF ({type(exc).__name__}). Is Google Chrome installed? "
                                     "The terminal running Mashq shows the details.") from exc


@router.get("/worksheets/{worksheet_id}/preview")
def preview(request: Request, worksheet_id: int, kind: str = "student"):
    """The PDF's pages as images. Before anything is approved, it shows every question."""
    db = _state(request).db
    if kind not in ("student", "key"):
        raise HTTPException(400, "kind must be student or key")
    worksheet = _worksheet(db, worksheet_id)
    questions = _questions(db, worksheet_id)
    if not questions:
        raise HTTPException(409, "This worksheet has no questions.")
    approved = [q for q in questions if q["approved"]]
    pdf_bytes = _build_pdf(worksheet, approved or questions, kind == "key")
    return {"pages": ["data:image/png;base64," + base64.b64encode(page).decode()
                      for page in ingest.pdf_to_images(pdf_bytes)],
            "draft": not approved, "shown": len(approved or questions), "total": len(questions)}


@router.get("/worksheets/{worksheet_id}/pdf")
def pdf(request: Request, worksheet_id: int, kind: str = "student"):
    db = _state(request).db
    if kind not in ("student", "key"):
        raise HTTPException(400, "kind must be student or key")
    worksheet = _worksheet(db, worksheet_id)
    approved = [q for q in _questions(db, worksheet_id) if q["approved"]]
    if not approved:
        raise HTTPException(409, "Approve at least one question first.")
    key = kind == "key"
    return Response(_build_pdf(worksheet, approved, key), media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{render.filename(worksheet, key)}"'})
