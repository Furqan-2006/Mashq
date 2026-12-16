"""Plain-language explanations of failures, for the teacher. The technical text stays available."""
import re

# (what to look for in the technical text, what it means, what to do)
CAUSES = [
    (r"wants payment", "A model asked for payment.", "Choose a free model (ending in :free) or add credit."),
    (r"error 429|asks to wait|rate limit|too many requests",
     "The model services are busy or you have used up their free allowance for now.",
     "Wait a minute and try again, or ask for fewer questions at a time."),
    (r"ReadTimeout|did not answer in time|took too long|timed out",
     "A model took too long to answer.", "Try again. Free models are slow when many people use them."),
    (r"could not be reached|ConnectError|ConnectTimeout|Connection refused",
     "A model service could not be reached.",
     "Check your internet connection. For the model on this computer, check that Ollama is running."),
    (r"error 40[13]", "A key was refused.", "Check the API key in .env and restart."),
    (r"error 404", "A model name was not found.", "Check the model names in .env, or run `ollama list`."),
    (r"exceeds the available context|too large|cut off",
     "The request was bigger than a model accepts.", "Choose fewer pages or fewer questions at a time."),
    (r"error 5\d\d", "A model service had a problem on its side.", "Try again in a moment."),
    (r"unusable reply|did not match the expected format",
     "A model replied in a form the app could not use.", "Try again."),
    (r"not set up to read pages", "", ""),
]


def explain(technical: str) -> str:
    """One or two sentences: what went wrong and what to do. Empty if nothing matches."""
    meanings, advice = [], []
    for pattern, meaning, todo in CAUSES:
        if meaning and re.search(pattern, technical, re.I) and meaning not in meanings:
            meanings.append(meaning)
            advice.append(todo)
    if not meanings:
        return ""
    return " ".join(meanings[:2]) + " " + advice[0]


def friendly(technical: str, doing: str = "") -> str:
    """'<what you were doing> failed. <cause and advice>' plus the technical text, shortened."""
    lead = f"{doing} failed. " if doing else ""
    why = explain(technical) or "The models could not answer."
    detail = re.sub(r"^No provider could answer\.\s*", "", technical).strip()
    return f"{lead}{why} (Details: {detail[:500]})"


# kind, whether waiting and trying again can help, and how long to wait (seconds) if no hint is given
KINDS = [
    (r"wants payment", "payment", False, 0),
    (r"error 40[13]", "key", False, 0),
    (r"error 404", "model", False, 0),
    (r"exceeds the available context|too large|cut off", "size", False, 0),
    (r"error 429|asks to wait|rate limit|too many requests", "busy", True, 45),
    (r"ReadTimeout|did not answer in time|took too long|timed out", "slow", True, 20),
    (r"could not be reached|ConnectError|ConnectTimeout|Connection refused", "unreachable", True, 20),
    (r"error 5\d\d", "server", True, 20),
    (r"unusable reply|did not match the expected format|No usable questions came back", "format", True, 3),
]


def classify(technical: str) -> dict:
    """{'kind', 'retry', 'wait'}: whether trying again may work, and after how many seconds."""
    hinted = [int(n) for n in re.findall(r"wait (\d+) seconds", technical)]
    for pattern, kind, retry, wait in KINDS:
        if re.search(pattern, technical, re.I):
            return {"kind": kind, "retry": retry, "wait": min(120, max(wait, *hinted)) if hinted and retry else wait}
    return {"kind": "other", "retry": False, "wait": 0}
