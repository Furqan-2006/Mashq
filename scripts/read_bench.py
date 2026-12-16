"""Test how accurately an OpenRouter model reads pages. THIS SENDS REQUESTS TO THE MODEL.

Usage:  .venv/bin/python scripts/read_bench.py <model id> [<model id> ...]

It reads three already-stored pages again and counts how many known items come back right.
The truth below belongs to the Maths book in material/ (pages 8, 22 and 23 of its stored
reading). Change TRUTH if the book or the pages change. Scores are what a model earns, not a
guarantee: always look at a few pages by eye too.
"""
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402
from app.pipeline.extract import extract_page  # noqa: E402
from app.providers.openai_compatible import OpenAICompatibleProvider  # noqa: E402

TRUTH = {
    8: [r"\frac{1}{5}", r"\frac{\sqrt{2}}{8}", r"\frac{5}{\sqrt{6}}", r"\frac{2}{8}", r"\frac{1}{\sqrt{3}}", r"\sqrt{8}",
        r"\sqrt{5}", r"\frac{22}{3}", r"\frac{1}{\pi}", r"\frac{11}{12}", r"\frac{5}{8}", r"\frac{4}{18}",
        r"\frac{1}{15}", r"\frac{49}{8}", r"\frac{207}{15}", r"\frac{50}{76}"],
    22: [r"(-\frac{3}{4})-(-\frac{4}{5})i", r"(-\frac{3}{4})+(-\frac{4}{5})i", "(-1,1)", "(-3,4)", "(-5,6)", "(-2,2)",
         "9i+4", "2i-1", "-1-i", "3i+1", "3+2i", "(4,9)"],
    23: [r"\overline{\overline{z}}=z", r"(\frac{4}{7})+(\frac{9}{10})i", r"(-\frac{9}{11})+(\frac{10}{9})i",
         r"\frac{1}{2}-3i", "2+3i", r"-2-3(-\frac{10}{9})i", "4x+3iy", "x+yi=-5+5i",
         r"x^2+iy^2=\frac{16}{9}+\frac{9}{25}i", r"y^2+\frac{x}{3}i=121-\frac{9}{5}i"],
}


def normal(text: str) -> str:
    text = re.sub(r"\\left|\\right|\\\(|\\\)|\\\[|\\\]|\$|\s|\\,|\\!", "", text)
    return text.replace("\\dfrac", "\\frac").replace("\\tfrac", "\\frac").replace("\\bar{", "\\overline{")


def main(models: list[str]) -> None:
    if not models:
        sys.exit(__doc__)
    cfg = load_settings().openrouter
    if not cfg:
        sys.exit("Set OPENROUTER_API_KEY first.")
    db = sqlite3.connect(f"file:{ROOT / 'data' / 'mashq.db'}?mode=ro", uri=True)
    for model in models:
        provider = OpenAICompatibleProvider("https://openrouter.ai/api/v1", cfg["api_key"], model, read_model=model)
        right = total = 0
        for page, items in TRUTH.items():
            image = Path(db.execute("SELECT image_path FROM pages WHERE number = ? AND status = 'done'",
                                    (page,)).fetchone()[0]).read_bytes()
            started = time.time()
            try:
                text = normal("\n".join(t.markdown for t in extract_page(provider, image).topics))
            except Exception as exc:  # a model that fails scores nothing on this page
                print(f"{model} p{page}: failed after {time.time() - started:.0f}s: {str(exc)[:150]}")
                total += len(items)
                continue
            missing = [i for i in items if normal(i) not in text]
            right += len(items) - len(missing)
            total += len(items)
            print(f"{model} p{page}: {len(items) - len(missing)}/{len(items)} in {time.time() - started:.0f}s, missing: {missing}")
        print(f"{model}: {right}/{total}")


main(sys.argv[1:])
