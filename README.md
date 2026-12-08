# Mashq

Mashq turns maths textbook PDFs or page photos into practice worksheets and quizzes. A teacher reviews every question before it reaches a student.

> **Status:** design stage. No working code yet.

## Planned features (version 1)

- Input from PDF, JPG or PNG, with page selection
- Worksheets or quizzes for maths, grades 1 to 12 (English medium)
- Choice of question count, difficulty mix and question types
- Estimated completion time
- Answer checking with a second model pass and SymPy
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

## Planned stack

| Part | Choice |
| --- | --- |
| Backend | Python, FastAPI |
| Client | HTML, CSS, JavaScript |
| Model | Gemini, behind a swappable provider interface |
| PDF input | PyMuPDF |
| Maths checking | SymPy |
| PDF output | HTML, KaTeX, headless Chromium |
| Storage | SQLite and local files |

## Roadmap

- [ ] Extraction
- [ ] Question generation
- [ ] Verification
- [ ] PDF export
- [ ] Web interface
- [ ] Deployment to Vercel (hosted database and object storage)
- [ ] Android client (Capacitor)

The first target is Ubuntu on a laptop.

## Planned layout

```
app/
  api/        routes, jobs
  pipeline/   ingest, extract, generate, verify, estimate, render
  providers/  model interface, gemini, fake (for tests)
  profiles/   grade profiles
  models/     schemas, database
  static/     web client, KaTeX
  templates/  worksheet, quiz, answer key
tests/
docs/ARCHITECTURE.md
```

## Safety rules for contributors

- Never commit API keys or `.env` files.
- Never commit textbook pages or student data.
- Treat uploaded files and model output as untrusted input.

## Licence

Not chosen yet. Note that PyMuPDF is licensed under AGPL or a commercial licence, which affects this choice.
