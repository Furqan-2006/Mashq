# Mashq

Mashq turns maths textbook PDFs or page photos into practice worksheets and quizzes. A teacher reviews every question before it reaches a student.

> **Status:** version 1. Tested end to end on a real Sindh Grade 9 textbook: reading pages, writing sheets of 10 to 30 questions, a second sheet from the same settings, answer checking and PDFs. Factorising and product questions have their answers checked by SymPy. Other question types rely on a second model and always show how well they were checked.

## Run it

Needs Python 3.11 or newer and Google Chrome (it makes the PDFs).

```bash
cp .env.example .env      # then add at least one key: Gemini, Groq or OpenRouter
./run.sh                  # installs what it needs, then open http://127.0.0.1:8000
```

The first start sets up a virtual environment and installs the packages, which takes about half a minute. The **Status** button shows which models are set up and what is missing. With no key, the page says what to add.

To try the screens without a key, run `MASHQ_PROVIDER=fake ./run.sh`. The content is made up.

Run the tests with `.venv/bin/python -m pytest`. They use fake providers and send nothing to a model.

With the default `MASHQ_PROVIDER=backup`, Mashq uses Groq, an OpenRouter pool of free models and Gemini, and moves to the next when one is busy or rate limited. You can also run page reading on your own computer with Ollama (off by default, see `.env.example`). The free tiers of these services may log what you send, so upload no student data.

## Features (version 1)

- Input from PDF, JPG or PNG, with page selection
- Worksheets or quizzes for maths, grades 1 to 12 (English medium)
- Questions taken only from the book's exercises, with new values
- Choice of question count, difficulty mix and question types
- Waits and retries by itself when a model is busy, and asks before a job is too big
- Estimated completion time
- Answer checking with a second model pass and SymPy
- Up to five different sheets from the same settings, with a page preview
- Review, edit and regenerate individual questions
- Downloadable PDF of the worksheet or quiz, plus a separate answer key

Not in version 1: other subjects, board-style model papers, student accounts, online attempts, auto-grading and generated figures.

## How it works

1. **Ingest** the selected pages.
2. **Extract** text and equations (LaTeX) with a vision model.
3. **Confirm** the extracted topics.
4. **Generate** questions for the chosen grade and settings.
5. **Verify** the answers.
6. **Review** and approve.
7. **Render** the PDFs.

## Stack

| Part | Choice |
| --- | --- |
| Backend | Python, FastAPI |
| Client | HTML, CSS, JavaScript |
| Model | Gemini, Groq and OpenRouter free models (or Ollama on your computer), behind a swappable provider interface |
| PDF input | PyMuPDF |
| Maths checking | SymPy |
| PDF output | HTML, KaTeX, headless Chromium |
| Storage | SQLite and local files |

## Limits

See [docs/LIMITS.md](docs/LIMITS.md) for usage limits, expected times, what Mashq does when a model is busy, and what each message means.

## Roadmap

- [x] Extraction
- [x] Question generation
- [x] Verification
- [x] PDF export
- [x] Web interface
- [ ] Deployment to Vercel (hosted database and object storage)
- [ ] Android client (Capacitor)

The first target is Ubuntu on a laptop.

## Layout

```
app/
  api/        routes, jobs
  pipeline/   ingest, extract, generate, verify, estimate, render
  providers/  model interface, gemini, openai_compatible (Groq, OpenRouter, Ollama), fake (for tests)
  profiles/   grade profiles
  models/     schemas, database
  static/     web client, KaTeX
  templates/  worksheet, quiz, answer key
tests/
docs/       architecture and build plan
```

## Safety rules for contributors

- Never commit API keys or `.env` files.
- Never commit textbook pages or student data.
- Treat uploaded files and model output as untrusted input.

## Licence

GNU Affero General Public License v3.0 (see [LICENSE](LICENSE)). It matches PyMuPDF, which Mashq depends on and which is also AGPL.
