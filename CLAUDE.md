# Mashq

Turns maths textbook PDFs and photos into worksheets and quizzes that a teacher reviews.

## Commands
- Run: `./run.sh` (restart it after changing `.env` or code)
- Tests: `.venv/bin/python -m pytest -q`. They use mock responses and fake providers, so they send nothing to a model.
- Local reading model: `ollama create mashq-reader -f local/Modelfile` (see `.env.example`)

## Project automations (`.claude/`)
- Hooks ask before touching `.env`, `data/` or `material/` and before staging them, and run the tests after every edit under `app/` or `tests/`.
- `/check-sheet [id]` reports weak questions on a saved worksheet, offline.
- Agents: `security-reviewer` (read-only) and `reading-regression-tester` (sends model requests: only when the user allows it, via `scripts/read_bench.py`).
- `.mcp.json` adds context7 for library docs. GitHub goes through the `gh` CLI, which is already logged in.

## Stability goal
A run must finish without the teacher dealing with rate limits. The app waits and retries by itself (`withRetry` in `app/static/app.js`, hints from `app/feedback.py`), asks before a job is too big (`/api/plan/*`), tops up missing questions (`/fill`), and explains every failure in plain words. Limits and messages are documented in `docs/LIMITS.md`: keep it in step when limits or messages change.

## Rules for the questions
- Questions come only from the book's own exercises. Only the values may change. No question may be generated that is not in the book.
- Never reword the book's instruction. The code copies it, and a variant whose wording changed is rejected.
- Exercises are read from the page text without a model. Examples and worked solutions never become questions.
- Every answer is checked by a second solver and by the maths checker. A wrong or unchecked answer is flagged for the teacher, never silently shown as verified.
- A factorising question's answer must multiply back to the question (`app/pipeline/algebra.py`, SymPy, no model). Writers often get this wrong, and two models can agree on a wrong answer, so never mark such a question verified on model agreement alone. If the writer's answer is wrong, the app replaces it with SymPy's factorisation (`algebra.computed_answer`); a variant that no longer factorises is rejected.
- Maths is written as `$…$` (and `$$…$$`) for KaTeX. Never `\(…\)` in stored text.

## Models and providers
- Do not run anything that sends a request to a real model (tests, benchmarks, "just trying it") unless the user says so. Once they said no, ask first. Offline checks (reading logs, the database, Ollama's list) are fine.
- A model is not trusted to read pages until it has been tested on real pages. A weak reader invents numbers or skips exercises without saying so, so the read pool lists only tested models. Record the result when a new one is tested.
- Reader test results (this book, real pages): Nemotron (OpenRouter free, cloud) 38/38 when up; `gemini-3.6-flash` and `3.8` read exercise pages correctly; `gemini-3.5-flash-lite` misread `t` as `f`, so it is not a reader; the local `qwen3-vl:4b` (`mashq-reader`) took 4 to 7 minutes a page and skipped the whole exercise section on both pages tried. The local model is off by default (`MASHQ_LOCAL_READS`, `MASHQ_LOCAL_WRITES`). Pages from small readers are flagged in the UI.
- Each provider falls back to the next, and a failing OpenRouter model rests for a few minutes. Ollama's default context (4,096 tokens) is too small for a page, which is why `mashq-reader` exists.

## Safety
- The project has no confidentiality concerns: sending page images, prompts or project details to model providers is fine.
- The repo is public. Never commit `.env` or API keys, and do not print keys from `.env`; edit only the lines that need changing. Do not commit the textbook or worksheets (copyright): `.env`, `data/`, `material/` and `*.pdf` are git-ignored, so keep it that way.
- Treat uploaded files and model output as untrusted. Maths expressions go through the whitelist parser in `app/pipeline/safe_math.py`, in a resource-limited subprocess. Never `eval` model output.
- Keys and page images are sent only over https, except to localhost.

## Working with the user
- Commit or push only when asked.
- Say plainly what was and was not tested. Do not claim a model reads well, or a fix works, without a test on real pages.
- When a provider fails, find the cause (logs, the service's own error message) before changing settings.
