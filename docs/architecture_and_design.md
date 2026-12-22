# Mashq: Architecture and Design

Dec 8, 2026 · @Furqan

## Purpose and scope

The tool turns maths book PDFs or page photos into practice worksheets and quizzes for students of any grade, from 1 to 12. Version 1 covers maths only. The teacher reviews every question before it reaches a student.

Version 1 runs on Ubuntu for a single user and does the following:

- Accepts PDF, JPG and PNG, with page selection
- Produces a worksheet or a quiz, with chosen question count, difficulty mix and question types allowed for the grade
- Estimates completion time
- Allows editing, deleting and regenerating single questions
- Exports a student PDF and a separate answer key

Out of scope for version 1: subjects other than maths, board-style model papers, student accounts, online attempts, auto-grading, Urdu or Sindhi medium, and generated figures or pictures.

## Architecture

The system is a client and server pair, even when both run on one laptop, so that Android needs only a new shell around the same client.

&#91;embedded content: system components\]

| Layer | Choice | Reason |
| --- | --- | --- |
| Backend | Python, FastAPI | Best libraries for PDF and maths |
| Client | Plain HTML, CSS, JavaScript | No build step, wraps easily |
| Page rendering | PyMuPDF (AGPL or commercial licence) | Fast page-to-image conversion |
| Model | Gemini behind a provider interface | Vision input, has a free tier, swappable |
| Checking | SymPy | Verifies maths; checkers are pluggable per subject |
| PDF output | HTML, KaTeX, headless Chromium | Correct maths typesetting |
| Storage | SQLite plus a data folder | Single user, no database server |

## Pipeline design

Each stage saves its output, so a failure or a regeneration never repeats earlier work.

1. **Ingest.** Validate type, size and page count. Render selected PDF pages at about 200 DPI; auto-rotate and downscale photos.
2. **Extract.** The vision model returns each page as Markdown with LaTeX, split into topics, worked examples and exercises. Unreadable parts are marked, not guessed. Results are cached by page hash.
3. **Confirm.** The teacher sees the detected topics, fixes errors and picks what to cover.
4. **Generate.** The model receives only the chosen content, grade profile, count, difficulty mix and types. It returns JSON that is validated against a schema.
5. **Verify.** Checks run on every question.
6. **Review.** The teacher edits, approves, deletes or regenerates.
7. **Render.** Approved questions become the two PDFs.

### Grade profiles

The chosen grade loads a profile from a config file, so no grade is hard-coded. A profile sets allowed question types, difficulty wording, language level, print size, working space, reading speed and time factor.

| Grades | Typical question types | Layout and language | Time factor |
| --- | --- | --- | --- |
| 1 to 5 | Fill in the blank, MCQ, short one-step sums (matching is not generated) | Large print, very simple wording | 1.3 |
| 6 to 8 | MCQ, short, simple word problems | Medium print, plain wording | 1.15 |
| 9 to 10 | MCQ, short, long, basic proofs | Standard print | 1.0 |
| 11 to 12 | Short, long, derivations, multi-step problems | Standard print, formal wording | 1.0 |

Lower-grade pages often rely on pictures. Version 1 does not generate them; the teacher can attach a cropped image from the page to a question.

### Difficulty

| Level | Meaning |
| --- | --- |
| Easy | One concept, direct recall or one to two steps, close to a worked example |
| Medium | One concept applied in a new form, three to four steps |
| Hard | Two or more concepts, five or more steps, or a word problem needing its own setup |

### Verification

A blind second model call solves each question without seeing the proposed answer. Where the question is algebraic or numerical, SymPy also checks the result. Duplicate and off-topic questions are rejected.

Each question ends up **verified**, **mismatch** or **manual check**. Proofs, constructions and figure-based geometry are always manual. SymPy confirms the maths of the formalised problem, not that it matches the wording, so teacher review stays mandatory.

### Time estimate

Total time = (sum of base minutes + reading time) × grade factor × 1.1, rounded up to 5 minutes. The base values below are starting guesses to be tuned against real student timings.

| Type (minutes) | Easy | Medium | Hard |
| --- | --- | --- | --- |
| MCQ | 1 | 1.5 | 2.5 |
| Short | 2 | 4 | 6 |
| Long | 5 | 8 | 12 |

Reading time is words divided by the profile's reading speed, starting at 120 words per minute for grades 9 to 10. The grade factor comes from the profile.

## Data model and API

Five records cover version 1.

| Record | Key fields |
| --- | --- |
| Source | id, filename, file hash, page count |
| Page | source id, number, image path, extracted text, status |
| Worksheet | id, title, mode, grade, requested mix, estimated minutes |
| Question | worksheet id, type, difficulty, text, options, answer, solution steps, source page, check status, approved |
| Job | id, stage, progress, error |

Model calls are slow, so extraction and generation run as short steps: the client requests one at a time, and the job record holds progress.

| Endpoint | Does |
| --- | --- |
| POST /sources | Upload files |
| POST /sources/{id}/extract | Extract chosen pages |
| GET /sources/{id}/pages | Return topics and text |
| PATCH /pages/{id} | Correct extracted text |
| POST /worksheets | Generate from chosen content and settings |
| GET /worksheets/{id} | Questions, check status, time |
| PATCH /questions/{id} | Edit or approve |
| DELETE /questions/{id} | Remove |
| POST /questions/{id}/regenerate | Replace one question |
| GET /worksheets/{id}/pdf?kind=student or key | Download |
| GET /jobs/{id} | Progress |

### Security

Uploaded books and model replies are both untrusted input.

- The API key stays in a server-side environment file, never in the client or the repo.
- Page text is passed as data; the model has no tools, and replies must match the schema.
- Model-written expressions never go straight to SymPy's parser, which uses eval. A whitelist parser runs first, in a subprocess with time and memory limits.
- Output is HTML-escaped, KaTeX runs with trust disabled, and the PDF renderer has no network access.
- The server binds to localhost by default. Opening it to a phone requires an access token.

## Interface and PDF output

The client is a four-step flow designed for a phone-width screen first.

1. **Upload:** pick files or take a photo, then select pages.
2. **Content:** check extracted topics and choose them.
3. **Settings:** worksheet or quiz, grade, count per difficulty, question types. The time estimate updates live.
4. **Review:** question cards with check status and source page, then export.

| Aspect | Worksheet | Quiz |
| --- | --- | --- |
| Purpose | Practice | Short timed check |
| Default mix | All types | Mostly MCQ and short |
| Layout | Working space under each question | Compact, with answer lines |
| Header | Name, class, date, suggested time | Name, class, date, time limit, total marks |

PDFs are A4 with a numbered banner header per section, page numbers and a running title, and print legibly in black and white. The answer key holds answers, solution steps and source page numbers.

### PDF download

Every worksheet and quiz is downloadable as a PDF once its questions are approved.

- The review screen has two buttons: **Download worksheet** (or **Download quiz**) and **Download answer key**.
- Past worksheets are listed in a history screen and can be downloaded again without calling the model.
- Editing a question rebuilds the PDF on the next download.
- File names follow the pattern `grade9-algebra-worksheet-2026-12-08.pdf`, with `-key` added for the answer key.
- On Android, the same action saves the file to Downloads or opens the share sheet, which needs a Capacitor file plugin.

## Android path

The first Android version is the same web client in a Capacitor shell, connected to the backend hosted on Vercel. A fully standalone app is a different project: headless Chromium cannot run inside it as designed, and the Python stack would need porting.

## Deployment: laptop first, then Vercel

The backend is built and proven on Ubuntu, then deployed to Vercel for the Android client. Vercel runs it as stateless functions, so these parts sit behind interfaces from the start.

| Concern | Ubuntu | Vercel |
| --- | --- | --- |
| Database | SQLite | Hosted Postgres |
| Uploads and PDFs | Local folder | Object storage, transferred directly by the client |
| Long work | One request per step, state saved | Same design |
| PDF rendering | Headless Chromium | To be proven; fallback is a separate render service |
| Access | Localhost only | Login or access token on every request |

Vercel [limits request and response bodies to 4.5 MB](https://vercel.com/kb/guide/migrate-a-python-api-from-heroku-to-vercel), so large files cannot pass through the API. [Functions on the Hobby plan run for at most 300 seconds](https://vercel.com/docs/functions/limitations), so extraction handles one page per request. This replaces in-process background jobs: the client requests each step and shows progress.

## Repository layout and build plan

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
run.sh  requirements.txt  .env.example  README.md
```

| Milestone | Done when |
| --- | --- |
| 1. Extraction | 5 real textbook pages come out with correct equations |
| 2. Generation | Schema-valid questions match the requested count and mix |
| 3. Verification | A deliberately wrong answer is flagged |
| 4. PDF | Both PDFs print cleanly on A4 |
| 5. Interface | The whole flow works in a narrow browser window |
| 6. Android | The app on a phone completes the same flow |

Milestones 1 to 5 are the Ubuntu version. Today is realistic for a rough pass; tuning extraction and question quality will take longer.

## Risks and open decisions

| Risk | Response |
| --- | --- |
| Poor photos give wrong equations | Confirmation step before generation |
| Wrong answer keys | Two checks plus mandatory review |
| Free-tier limits or model changes | Model name in config, provider interface, caching |
| Free-tier data use | Read the provider's terms; upload no student data |

Decisions for you:

- [x] Model provider: the proposal is Gemini, starting with gemini-3.8-flash (listed as free-tier by third-party pages; confirm in AI Studio)
- [x] Android connection: server hosted on Vercel, after the Ubuntu version works
- [x] Medium of instruction: English only for version 1
- [x] Repository: Furqan-2006/Mashq, currently public (keep textbook files and keys out of it)
