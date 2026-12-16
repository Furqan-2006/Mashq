"""List the questions on a worksheet that are not verified, and any that break the book rules."""
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

DB = Path(__file__).resolve().parents[4] / "data" / "mashq.db"
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row
wanted = sys.argv[1] if len(sys.argv) > 1 else None
sheet = db.execute("SELECT * FROM worksheets WHERE id = ?" if wanted else
                   "SELECT * FROM worksheets ORDER BY id DESC LIMIT 1", (wanted,) if wanted else ()).fetchone()
if not sheet:
    sys.exit("No such worksheet.")
questions = db.execute("SELECT * FROM questions WHERE worksheet_id = ? ORDER BY id", (sheet["id"],)).fetchall()
print(f"Worksheet {sheet['id']}: {sheet['title']!r}, grade {sheet['grade']}, {len(questions)} questions")
print("Checks:", dict(Counter(q["check_status"] for q in questions)))
problems = []
for n, q in enumerate(questions, 1):
    options = json.loads(q["options"] or "[]")
    flags = []
    if q["check_status"] in ("mismatch", "manual", "unchecked"):
        flags.append(f"{q['check_status']}: {q['check_note'] or 'not checked yet'}")
    if "\\(" in q["text"] or "\\[" in q["text"]:
        flags.append("maths not written with $...$")
    if q["type"] == "mcq" and len({o.strip().lower() for o in options}) != len(options):
        flags.append("repeated options")
    if not (q["answer"] or "").strip():
        flags.append("no answer")
    if not q["source_page"]:
        flags.append("no source page")
    if flags:
        problems.append(f"  Q{n} [{q['type']}, book {q['topic']}, p{q['source_page']}] {q['text'][:70]!r}\n      " + "\n      ".join(flags))
print("\n".join(problems) if problems else "No problems found.")
