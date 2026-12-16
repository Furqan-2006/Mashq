"""Ask before touching the private files: .env (keys), data/ (the database) and material/ (the book).

Reads the tool call as JSON on stdin. Printing a decision asks the user; printing nothing allows.
"""
import json
import re
import sys

PROTECTED = re.compile(r"(^|/)(\.env|data/|material/)(?!\.example)")
READERS = r"\b(cat|head|tail|less|more|bat|grep|rg|awk|sed|cp|mv|rm|tee)\b"
STAGING = r"\bgit\s+(add|commit\s+-a|stage)\b"


def ask(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": reason}}))


def main() -> None:
    call = json.load(sys.stdin)
    args = call.get("tool_input", {})
    if call.get("tool_name") == "Bash":
        command = args.get("command", "")
        private = re.search(r"(^|[\s/'\"])\.env(?![.\w])|\bmaterial/|\bdata/mashq", command)
        if private and re.search(READERS, command):
            ask("This command reads or changes .env, data/ or material/ (API keys, the database, the book).")
        elif re.search(STAGING, command) and (re.search(r"\s(-f|--force)\b", command) or private):
            ask("This would stage a private file (.env, data/ or material/). They must never be committed.")
        return
    path = args.get("file_path") or args.get("notebook_path") or ""
    if PROTECTED.search(path):
        ask(f"{path} is private (API keys, the database or the book). Edit it only on request.")


main()
