---
name: check-sheet
description: Report which questions on a saved worksheet failed the answer checks or break the book rules. Offline; sends nothing to a model.
disable-model-invocation: true
argument-hint: "[worksheet id; default: the latest]"
---

Run the report on the saved database (read-only):

```
.venv/bin/python .claude/skills/check-sheet/scripts/report.py $ARGUMENTS
```

Then tell the user, in plain words:
- how many questions are verified, need a manual check, mismatch or are unchecked;
- each mismatch or manual one, with its note and what is probably wrong (the answer, the question, or a checker that could not read the maths);
- any rule problem the script lists (`\(` maths, repeated options, no answer, a question with no source page).

Do not fix questions or call a model. Fixing or re-verifying happens in the app, or when the user asks.
