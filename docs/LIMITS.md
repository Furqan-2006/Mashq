# Limits and what Mashq tells you

Mashq relies on free model services and, optionally, a model on your own computer. Free services
are shared, so they are sometimes busy. Mashq is built to wait, retry and tell you what is
happening instead of failing. Press **Status** in the app to see the current setup and speeds.

## Limits of the app

| What | Limit | Why |
| --- | --- | --- |
| File size | 200 MB each (`MASHQ_MAX_UPLOAD_MB`) | Textbook PDFs are large |
| Files per upload | 20 | |
| Pages in one file | 600 | |
| Pages read in one go | 30 | Shorter runs are quicker to review, and a problem costs less |
| Pages read at once | 3 in the cloud (1 if you switch on the local reader) | A laptop reads one page at a time |
| Questions per run | 1 to 40 per sheet; over 25 in all, you are asked first | Big sheets are slow and more likely to hit model limits |
| Sheets per run | 5 (10 in a set) | |
| PDFs | one is made at a time | One headless browser |

## How long things take

| Job | Typical time | Measured? |
| --- | --- | --- |
| Reading a page in the cloud (Nemotron) | 10 to 25 seconds | Yes |
| Reading a page in the cloud when the free services are busy | 1 to 3 minutes, sometimes more | Yes: Nemotron's free service was down (503) and Gemini timed out and retried |
| Reading a page on this computer (`qwen3-vl:4b`, a 4 GB GPU) | 4 to 7 minutes | Yes, on 2 pages |
| Writing 10 questions | about 6 to 30 seconds | Yes |
| Checking 10 answers | about 5 to 30 seconds | Yes |

Times grow when the free services are busy. Before a long reading job (over about 10 minutes)
Mashq tells you the estimate and offers to read fewer pages.

## What the models limit

These limits belong to the services, not to Mashq, and they change. The free plans are the usual
cause of waiting.

- **Groq** limits how many tokens you can send per minute. A big request is refused or told to wait.
- **OpenRouter free models** (ending in `:free`) share a queue. They can be slow or time out, and
  they have daily caps (higher once you add credit). See openrouter.ai for the current numbers.
- **Gemini free plan** often answers 429 (too many requests) or 503 (overloaded).
- **The model on this computer** has no limits, but on a 4 GB GPU laptop it is far too slow (4 to 7
  minutes a page) and it skipped the whole exercise section on both pages tried, without a warning.
  It is therefore **off by default**. Switch it on only with `MASHQ_LOCAL_READS=1` / `MASHQ_LOCAL_WRITES=1`
  (see `.env.example`). Pages it reads are marked "read by a small model".
- **Reading accuracy:** Gemini's lite model misread letters (`t` as `f`), so it no longer reads pages.
  Pages read by a small model carry a warning: check every formula against the page image.

## What Mashq does when a model is busy

1. The next model in the list answers (Status shows the order). A model that fails rests for 5
   minutes, or an hour if it asks for payment.
2. If every model is busy, Mashq tells you which kind of problem it is, waits, and tries again by
   itself. It waits longer each time and tries up to 6 times. A countdown is shown, and **Stop**
   cancels. Pages already read are saved, so nothing is read twice.
3. If it still fails, it says what to do. A page that failed does not stop the others.
4. Questions that come back wrong are rejected and asked for again (3 rounds). If fewer than you
   asked for are left, Mashq writes the missing ones (2 more rounds) and says why any were
   rejected. **Write missing questions** tries again later.

## Messages and what to do

| Message | Meaning | What to do |
| --- | --- | --- |
| "The model services are busy" | Rate limit hit | Wait. Mashq retries. Or ask for fewer questions |
| "A model took too long to answer" | Slow free model | Wait. Mashq retries |
| "A model service could not be reached" | No internet, or Ollama is not running | Check the internet; run `ollama serve` |
| "A key was refused" | Wrong or expired key | Fix the key in `.env`, restart |
| "A model name was not found" | Typo in `.env` | Check `MASHQ_POOL_*`, run `ollama list` |
| "wants payment" | A model is not free | Use a `:free` model or add credit |
| "No model can read pages" | Nothing set up to read | Set up the local model, or add a key |
| "Ollama does not have the model" | `mashq-reader` not built | `ollama create mashq-reader -f local/Modelfile` |
| "These topics have N exercise items" | Fewer exercises than questions | Choose more pages, or ask for fewer |
| "gave the book's question with the same numbers" | A written question was the book's own, unchanged | Nothing: it is rejected and asked for again |
| "Could not make the PDF (ErrorName)" | Chrome failed to start or render | Read the terminal running Mashq for the real error |
| "N pages could not be read" | Busy or failed | Press **Read selected pages** again: only those are retried |

## What Mashq checks, and what it cannot

- Questions come only from the book's exercises, with new values. The book's instruction is copied,
  and a question whose wording changed is rejected.
- Every answer is checked by a second solver and by SymPy. Factorisations are also expanded to be
  sure they multiply back to the question, and must be factorised completely (a bracket that still
  splits, such as `2(3a²+8ab+4b²)`, is rejected and asked again).
- "Find product of", "Expand" and "Simplify" questions with letters in them are also checked by SymPy:
  the answer must equal the expression. This catches a formula answer that no longer fits after the
  values were changed.
- When new values leave a factorising question that cannot be factorised with whole numbers, it is
  rejected and asked again. If the writer's factorisation is wrong or unfinished, the app puts in the
  correct one worked out by SymPy, so these answers are never a model's guess.
- Answers left blank (`_____`), unfinished (a `?` or `...`) or with broken symbols are rejected.
- "Verify that ..." questions always need your check.
- Difficulty is a rough rating from the length of the exercise, so a sheet from short factorising
  exercises may have no "hard" questions even if you ask for some. The total number is still met.
- **Verified** means the checks agree, not that the answer is certainly right. **Need your check**
  and **look wrong** always need you. You approve every question before a PDF can be made.
- Models can misread a page. Each page shows who read it: compare it with the page image.
- Drawings, figures, proofs and some word problems cannot be checked automatically.
