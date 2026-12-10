import os
from dataclasses import dataclass
from pathlib import Path

# Best model first for each job; the rest take over when one is busy or rate limited.
# read: the strongest reader tested. write: the quickest. check: stronger than the writer,
# so the second opinion is more independent.
MODEL_ORDERS = {
    "read": "gemini-3.6-flash,gemini-3.8-flash,gemini-3.5-flash-lite",
    "write": "gemini-3.5-flash-lite,gemini-3.6-flash,gemini-3.8-flash",
    "check": "gemini-3.6-flash,gemini-3.8-flash,gemini-3.5-flash-lite",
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
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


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


def _model_orders() -> dict[str, tuple[str, ...]]:
    return {job: tuple(name.strip() for name in (
        os.environ.get(f"MASHQ_{job.upper()}_MODELS") or default).split(",") if name.strip())
        for job, default in MODEL_ORDERS.items()}


def _backups() -> tuple[dict, ...]:
    found = []
    for prefix in ("MASHQ_BACKUP", "MASHQ_BACKUP2"):
        url, key, model = (os.environ.get(f"{prefix}_{part}", "") for part in ("URL", "KEY", "MODEL"))
        if url and key and model:
            found.append({"base_url": url, "api_key": key, "model": model,
                          "read_model": os.environ.get(f"{prefix}_READ_MODEL", "")})
    return tuple(found)


def load_settings() -> Settings:
    _load_env_file(ROOT / ".env")
    data_dir = Path(os.environ.get("MASHQ_DATA_DIR") or "data")
    return Settings(
        data_dir=data_dir if data_dir.is_absolute() else ROOT / data_dir,
        provider=os.environ.get("MASHQ_PROVIDER") or "gemini",
        api_key=os.environ.get("GEMINI_API_KEY", ""),
        models=_model_orders(),
        host=os.environ.get("MASHQ_HOST") or "127.0.0.1",
        port=int(os.environ.get("MASHQ_PORT") or 8000),
        token=os.environ.get("MASHQ_TOKEN", ""),
        backups=_backups(),
        max_upload_bytes=int(os.environ.get("MASHQ_MAX_UPLOAD_MB") or 200) * 1024 * 1024,
    )
