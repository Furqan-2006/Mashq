"""After an edit to the app or its tests, run the tests. They use mock replies only, so no model is called.

Exit code 2 sends the failures back to Claude.
"""
import json
import os
import re
import subprocess
import sys

path = json.load(sys.stdin).get("tool_input", {}).get("file_path", "")
if re.search(r"/(app|tests)/.*\.py$", path):
    root = os.environ.get("CLAUDE_PROJECT_DIR", ".")
    done = subprocess.run([f"{root}/.venv/bin/python", "-m", "pytest", "-q", "-x", "--no-header"],
                          cwd=root, capture_output=True, text=True)
    if done.returncode:
        print("Tests failed after this edit:\n" + done.stdout[-3000:], file=sys.stderr)
        sys.exit(2)
