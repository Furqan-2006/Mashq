# Mashq

Mashq turns maths textbook PDFs or page photos into practice worksheets and quizzes. A teacher reviews every question before it reaches a student.

> **Status:** version 1 is built and has been tried on a real textbook: two 20-question worksheets from a full chapter. Nemotron as the main model is new and not yet tried on real pages.

## Run it

Needs Python 3.11 or newer and Google Chrome (used to make the PDFs).

```bash
cp .env.example .env      # add your NVIDIA_API_KEY and GEMINI_API_KEY
./run.sh                  # then open http://127.0.0.1:8000
```

To try the screens without a key, run `MASHQ_PROVIDER=fake ./run.sh`. The content is made up.

Run the tests with `.venv/bin/python -m pytest`.

`.env.example` sets `MASHQ_PROVIDER=hybrid` (pages are read by Ollama on this computer, questions by Groq, OpenRouter or Gemini). Without Ollama, set `MASHQ_PROVIDER=nvidia` or `gemini`. With `nvidia`, Nemotron (NVIDIA's API) answers first. When it is busy or rate limited, Gemini takes over, then any backup provider. Set `MASHQ_PROVIDER=gemini` to put Gemini first again. With an `OPENROUTER_API_KEY`, OpenRouter also joins as a pool of models for each job (reading, writing, checking); see `.env.example`.

On the free tiers, NVIDIA and Google may log or use what you send, and NVIDIA's free tier is for trying models, not production. Read the terms and upload no student data.

## Features (version 1)

- Input from PDF, JPG or PNG, with page selection
- Worksheets or quizzes for maths, grades 1 to 12 (English medium)
- Questions taken only from the book's exercises, with new values
- Choice of question count, difficulty mix and question types
- Automatic switch from Nemotron to Gemini, or a backup provider, when one is busy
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
| Model | NVIDIA Nemotron, with Gemini as fallback, behind a swappable provider interface |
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
  providers/  model interface, gemini, openai_compatible (Nemotron, backups), fake (for tests)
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

Not chosen yet. Note that PyMuPDF is licensed under AGPL or a commercial licence, which affects this choice.
