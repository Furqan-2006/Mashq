"""Put $ delimiters around LaTeX that arrived without them, so it is typeset."""
import re

MATH = re.compile(r"(\$\$.+?\$\$|(?<!\\)\$.+?(?<!\\)\$)", re.S)
# A token is a run without spaces, except that spaces inside {braces} belong to it.
TOKEN = re.compile(r"(?:\{(?:[^{}]|\{[^{}]*\})*\}|[^\s{}]|[{}])+")
WORD = re.compile(r"[(\"']*(?:[A-Za-z]{2,}(?:[-'.][A-Za-z]+)*\.?|[aAI])[)\"'.,:;?!]*")
NEEDS_MATH = re.compile(r"\\[A-Za-z]+|\^|_\{")


def _wrap_line(line: str) -> str:
    out, run = [], []  # run: consecutive tokens that are not English words
    position = 0

    def flush():
        nonlocal position
        if not run:
            return
        start, end = run[0].start(), run[-1].end()
        body = line[start:end].rstrip(".,:;?!")
        if NEEDS_MATH.search(body):
            out.append(line[position:start] + f"${body}$")
            position = start + len(body)
        run.clear()

    for token in TOKEN.finditer(line):
        if WORD.fullmatch(token[0]):
            flush()
        else:
            run.append(token)
    flush()
    return "".join(out) + line[position:]


def delimit(text: str) -> str:
    if len(re.findall(r"(?<!\\)\$", text)) % 2:  # a $ was left unclosed
        text = re.sub(r"(?<!\\)\$([^$,;]*)(?=[,;][^$]*$)", r"$\1$", text)
        if len(re.findall(r"(?<!\\)\$", text)) % 2:
            return text
    parts = MATH.split(text)
    # Even positions are outside any existing maths.
    for i in range(0, len(parts), 2):
        if "\\(" not in parts[i] and "\\[" not in parts[i]:
            parts[i] = "\n".join(_wrap_line(line) for line in parts[i].split("\n"))
    return "".join(parts)


def delimit_question(q: dict) -> dict:
    return {**q, "text": delimit(q["text"]), "answer": delimit(q["answer"]),
            "options": [delimit(o) for o in q["options"]],
            "solution_steps": [delimit(s) for s in q["solution_steps"]],
            "pairs": [{k: delimit(v) for k, v in p.items()} for p in q["pairs"]]}
