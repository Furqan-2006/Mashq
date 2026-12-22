"""What the app can do right now, what it will cost in time, and what is wrong with the setup."""
import json
import statistics
import time
from urllib.parse import urlsplit

import httpx

# Seconds per page until real readings give a better figure.
DEFAULT_SECONDS = {"local": 90, "cloud": 20}
COMFORTABLE_MINUTES = 10  # above this, the teacher is asked before a job starts
MAX_PAGES_PER_READ = 30
MAX_QUESTIONS = 40
BIG_SHEET = 25
MAX_SHEETS = 5

# Readers that make mistakes without saying so: pages they read carry a warning.
WEAK_READERS = ("flash-lite", "gemma", "on this computer")


def is_weak_reader(read_by: str) -> bool:
    return any(name in read_by for name in WEAK_READERS)


_local_cache: dict = {"at": 0.0, "value": None}


def local_state(settings) -> dict | None:
    """Is the Ollama model reachable and installed? None if no local model is set up."""
    if not settings.local:
        return None
    if time.monotonic() - _local_cache["at"] < 15 and _local_cache["value"]:
        return _local_cache["value"]
    model = settings.local["read_model"] or settings.local["model"]
    parts = urlsplit(settings.local["base_url"])
    try:
        reply = httpx.get(f"{parts.scheme}://{parts.netloc}/api/tags", timeout=2)
        names = {m.get("name", "") for m in reply.json().get("models", [])}
        present = model in names or f"{model}:latest" in names
        value = {"model": model, "reachable": True, "present": present,
                 "message": "ready" if present else f"Ollama does not have the model '{model}'. Run: ollama create {model} -f local/Modelfile"}
    except (httpx.HTTPError, ValueError, json.JSONDecodeError):
        value = {"model": model, "reachable": False, "present": False,
                 "message": "Ollama is not running. Start it with: ollama serve"}
    _local_cache.update(at=time.monotonic(), value=value)
    return value


def readers_first_local(settings) -> bool:
    return bool(settings.local and settings.local["read_model"]) and settings.provider in ("local", "hybrid")


def parallel_pages(settings) -> int:
    """A model on this computer reads one page at a time; the cloud can take three."""
    return 1 if readers_first_local(settings) else 3


def reading_speed(db, settings) -> dict:
    """Seconds per page, from the last readings of each kind (this computer or the cloud)."""
    seen: dict[str, list[float]] = {"local": [], "cloud": []}
    for page in db.all("SELECT extracted FROM pages WHERE status = 'done' ORDER BY id DESC LIMIT 60"):
        data = page["extracted"] or {}
        if isinstance(data.get("seconds"), (int, float)):
            seen["local" if "on this computer" in data.get("read_by", "") else "cloud"].append(data["seconds"])
    return {kind: round(statistics.median(v[:15])) if len(v) >= 2 else DEFAULT_SECONDS[kind]
            for kind, v in seen.items()}


def plan_reading(db, settings, pages: int) -> dict:
    where = "local" if readers_first_local(settings) else "cloud"
    per_page = reading_speed(db, settings)[where]
    parallel = parallel_pages(settings)
    minutes = max(1, round(pages * per_page / parallel / 60))
    fit = max(1, int(COMFORTABLE_MINUTES * 60 * parallel / per_page))
    ok = pages <= MAX_PAGES_PER_READ and minutes <= COMFORTABLE_MINUTES
    place = "on this computer" if where == "local" else "in the cloud"
    message = (f"Reading {pages} page{'s' if pages != 1 else ''} {place} will take about {minutes} "
               f"minute{'s' if minutes != 1 else ''}.")
    if not ok:
        message += f" That is long. Reading about {min(fit, MAX_PAGES_PER_READ)} pages at a time is quicker to review, and a problem part-way costs less."
    return {"pages": pages, "minutes": minutes, "where": where, "ok": ok,
            "fit": min(fit, MAX_PAGES_PER_READ), "message": message}


CHROME_PROBLEM = "Google Chrome was not found, so PDFs cannot be made. Install Google Chrome (the worksheet page still works)."


def has_chrome() -> bool:
    """Google Chrome or Chromium, which makes the PDFs. Playwright's own copy counts too."""
    import shutil
    names = ("google-chrome", "google-chrome-stable", "chrome", "chromium", "chromium-browser")
    if any(shutil.which(n) for n in names):
        return True
    from pathlib import Path
    for known in ("/Applications/Google Chrome.app", "C:/Program Files/Google/Chrome/Application/chrome.exe"):
        if Path(known).exists():
            return True
    return any(Path.home().glob(".cache/ms-playwright/chromium-*"))


def setup(settings) -> dict:
    """Who reads, writes and checks, in the order they are tried, and what is wrong."""
    if settings.provider == "fake":
        demo = ["demo (made-up content, no model is called)"]
        return {"provider": "fake", "readers": demo, "writers": demo, "checkers": demo, "local": None,
                "problems": [] if has_chrome() else [CHROME_PROBLEM]}
    local = local_state(settings)
    cloud_read, cloud_write = [], []
    for b in settings.backups:
        host = urlsplit(b["base_url"]).hostname
        cloud_write.append(f"{b['model']} ({host})")
        if b.get("read_model"):
            cloud_read.append(f"{b['read_model']} ({host})")
    pool = settings.openrouter["pools"] if settings.openrouter else {}
    read = cloud_read + [f"{m} (OpenRouter)" for m in pool.get("read", ())]
    write = cloud_write + [f"{m} (OpenRouter)" for m in pool.get("write", ())]
    check = list(cloud_write) + [f"{m} (OpenRouter)" for m in pool.get("check", ())]
    if settings.api_key:
        gemini = [f"{m} (Gemini)" for m in settings.models["read"][:1]]
        read, write, check = read + gemini, write + [f"{settings.models['write'][0]} (Gemini)"], check + [f"{settings.models['check'][0]} (Gemini)"]
    if settings.nvidia:
        read.append(f"{settings.nvidia['read_model']} (NVIDIA)")
        write.append(f"{settings.nvidia['model']} (NVIDIA)")
        check.append(f"{settings.nvidia['check_model'] or settings.nvidia['model']} (NVIDIA)")
    if local:
        me = f"{local['model']} on this computer"
        if settings.local["read_model"]:
            read = [me] + read if readers_first_local(settings) else read + [me]
        if settings.local["model"]:
            write.append(me)
            check.append(me)
    problems = [] if has_chrome() else [CHROME_PROBLEM]
    if settings.provider != "fake":
        if not read:
            problems.append("No model can read pages. Set up the model on this computer, or add an OpenRouter or Gemini key to .env.")
        if not write:
            problems.append("No model can write questions. Add a Groq, OpenRouter or Gemini key to .env.")
        if local and not (local["reachable"] and local["present"]):
            problems.append(f"Model on this computer: {local['message']}.")
    return {"provider": settings.provider, "readers": read, "writers": write, "checkers": check,
            "local": local, "problems": problems}
