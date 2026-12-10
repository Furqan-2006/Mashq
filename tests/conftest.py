import io
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, provider="fake", api_key="", models={},
                    host="127.0.0.1", port=0, token="")


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings), base_url="http://localhost", headers={"X-Mashq": "1"})


@pytest.fixture
def png():
    out = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(out, "PNG")
    return out.getvalue()
