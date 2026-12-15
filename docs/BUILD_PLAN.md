# Version 1 build plan

Scope is milestones 1 to 5 of `architecture_and_design.md` (the Ubuntu version).

| Step | Contents | Done when |
| --- | --- | --- |
| 0. Skeleton | Config, SQLite, provider interface, fake provider | Tests run without an API key |
| 1. Extraction | Upload, validation, page rendering, cached extraction | 5 real textbook pages come out with correct equations (done with Gemini; repeat with Nemotron) |
| 2. Generation | Grade profiles, schema-checked questions, time estimate | Count and difficulty mix match the request |
| 3. Verification | Blind second solve, whitelist parser, SymPy in a subprocess | A deliberately wrong answer is flagged |
| 4. PDF | Worksheet, quiz and answer key through headless Chrome | Both PDFs print cleanly on A4 |
| 5. Interface | Four-step web client and history | The whole flow works in a narrow window |

Android and Vercel (milestone 6) come after version 1.

## Changes from the design, requested while testing

- Questions come only from the book's exercises, with new values. The book's
  instruction is copied by code, so matching questions are not generated.
- A busy or failing Gemini model is replaced by the next one in a fallback list.

- Nemotron, through NVIDIA's OpenAI-compatible API, is the first model, because
  Gemini's free tier hit its rate limits quickly. Gemini takes over when Nemotron fails.
  Nemotron thinks only when checking answers.

- Numbered exercises are read from the page text in code. A model is asked only
  about topics laid out differently.

## Simplifications in version 1

- No `jobs` table or `/jobs/{id}`. The client makes one request per page (three at a time)
  and one to check all of a worksheet's answers. Page and question status
  hold the progress.
- PDF pages are rendered when needed, not all at upload.
