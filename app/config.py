import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .providers.pool import DEFAULT_POOLS as POOLS

# Best model first for each job; the rest take over when one is busy or rate limited.
# read: the strongest reader tested. write: the quickest. check: stronger than the writer,
# so the second opinion is more independent.
MODEL_ORDERS = {
    "read": "gemini-3.6-flash,gemini-3.8-flash",  # the lite model misread letters (t as f)
    "write": "gemini-3.5-flash-lite,gemini-3.6-flash,gemini-3.8-flash",
    "check": "gemini-3.6-flash,gemini-3.8-flash,gemini-3.5-flash-lite",
}
# NVIDIA's hosted Nemotron models (OpenAI-compatible). Model ids change: check build.nvidia.com.
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODELS = {
    "model": "nvidia/nemotron-3-super-120b-a12b",  # lists and rewrites exercises, and checks answers
    "read_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",  # reads page images
    "check_model": "",  # empty: the same as model
}
ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip()
            if value[:1] not in ("\"", "'"):
                value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].strip()  # a note after the value
            os.environ.setdefault(key.strip(), value.strip("\"'"))


@dataclass
class Settings:
    data_dir: Path
    provider: str
    api_key: str
    models: dict[str, tuple[str, ...]]
    host: str
    port: int
    token: str
    max_upload_bytes: int = 200 * 1024 * 1024
    max_pages: int = 600
    backups: tuple[dict, ...] = ()  # other providers, tried after Gemini
    nvidia: dict | None = None  # Nemotron settings, if NVIDIA_API_KEY is set
    local: dict | None = None  # a model on this computer (Ollama), if MASHQ_LOCAL_READ_MODEL is set
    openrouter: dict | None = None  # key and a pool of models for each job, if there is a key


def _model_orders() -> dict[str, tuple[str, ...]]:
    return {job: tuple(name.strip() for name in (
        os.environ.get(f"MASHQ_{job.upper()}_MODELS") or default).split(",") if name.strip())
        for job, default in MODEL_ORDERS.items()}


def _is_openrouter(url: str) -> bool:
    return urlsplit(url).hostname == "openrouter.ai"


def _backups() -> tuple[dict, ...]:
    found = []
    for prefix in ("MASHQ_BACKUP", "MASHQ_BACKUP2"):
        url, key, model = (os.environ.get(f"{prefix}_{part}", "") for part in ("URL", "KEY", "MODEL"))
        if url and key and model and not _is_openrouter(url):  # OpenRouter is served by the pool
            found.append({"base_url": url, "api_key": key, "model": model,
                          "read_model": os.environ.get(f"{prefix}_READ_MODEL", "")})
    return tuple(found)


def _openrouter() -> dict | None:
    """OPENROUTER_API_KEY, or the key of a backup that points at OpenRouter."""
    key, own = os.environ.get("OPENROUTER_API_KEY", ""), {}
    for prefix in ("MASHQ_BACKUP", "MASHQ_BACKUP2"):
        if _is_openrouter(os.environ.get(f"{prefix}_URL", "")) and os.environ.get(f"{prefix}_KEY"):
            key = key or os.environ[f"{prefix}_KEY"]
            own = {"model": os.environ.get(f"{prefix}_MODEL", ""),
                   "read": os.environ.get(f"{prefix}_READ_MODEL", "")}
    if not key:
        return None
    pools = {}
    for job, default in POOLS.items():
        listed = os.environ.get(f"MASHQ_POOL_{job.upper()}")
        models = [m.strip() for m in listed.split(",") if m.strip()] if listed else list(default)
        # A model chosen in the older backup settings goes first, if the pool is not set by hand.
        mine = own.get("read" if job == "read" else "model", "")
        if mine and not listed:
            models.insert(0, mine)
        pools[job] = tuple(dict.fromkeys(models))
    return {"api_key": key, "pools": pools}


def _nvidia() -> dict | None:
    key = os.environ.get("NVIDIA_API_KEY", "")
    if not key:
        return None
    found = {"base_url": os.environ.get("MASHQ_NVIDIA_URL") or NVIDIA_URL, "api_key": key}
    for part, default in NVIDIA_MODELS.items():
        found[part] = os.environ.get(f"MASHQ_NVIDIA_{part.upper()}", default)
    return found


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _local() -> dict | None:
    """A model run by Ollama or any local server with an OpenAI-style API.

    It is used only for the jobs switched on: MASHQ_LOCAL_READS and MASHQ_LOCAL_WRITES. A 4B model
    on a laptop missed whole exercises when reading pages and took 4 to 7 minutes a page, so
    both are off by default.
    """
    model = os.environ.get("MASHQ_LOCAL_READ_MODEL", "")
    reads, writes = _flag("MASHQ_LOCAL_READS"), _flag("MASHQ_LOCAL_WRITES")
    if not model or not (reads or writes):
        return None
    return {"base_url": os.environ.get("MASHQ_LOCAL_URL") or "http://localhost:11434/v1",
            "api_key": "local", "read_model": model if reads else "",
            "model": (os.environ.get("MASHQ_LOCAL_MODEL") or model) if writes else "",
            "deadline": float(os.environ.get("MASHQ_LOCAL_TIMEOUT") or 900), "max_waits": 0}


def load_settings() -> Settings:
    _load_env_file(ROOT / ".env")
    data_dir = Path(os.environ.get("MASHQ_DATA_DIR") or "data")
    nvidia = _nvidia()
    return Settings(
        data_dir=data_dir if data_dir.is_absolute() else ROOT / data_dir,
        provider=os.environ.get("MASHQ_PROVIDER") or ("nvidia" if nvidia else "gemini"),
        api_key=os.environ.get("GEMINI_API_KEY", ""),
        models=_model_orders(),
        host=os.environ.get("MASHQ_HOST") or "127.0.0.1",
        port=int(os.environ.get("MASHQ_PORT") or 8000),
        token=os.environ.get("MASHQ_TOKEN", ""),
        backups=_backups(),
        nvidia=nvidia,
        local=_local(),
        openrouter=_openrouter(),
        max_upload_bytes=int(os.environ.get("MASHQ_MAX_UPLOAD_MB") or 200) * 1024 * 1024,
    )
