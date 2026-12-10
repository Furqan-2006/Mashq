"""Offline provider for tests and demos. All content is made up."""
import re


class FakeProvider:
    def __init__(self):
        self.counter = 20

    def generate_json(self, task, instructions, data, schema, image=None):
        return getattr(self, f"_{task}")(data)

    def _extract(self, data):
        items = "\n".join(f"({label}) $x + {n} = {3 * n}$" for n, label in
                          enumerate(["i", "ii", "iii", "iv", "v", "vi"], start=1))
        return {"topics": [{"title": "Linear equations (demo)", "markdown": (
            "Demo content, not read from your page.\n\n### Worked examples\n$x + 90 = 91$\n\n"
            f"### Exercises\n1. Solve the following equation.\n{items}")}], "unreadable": []}

    def _exercises(self, data):
        found = []
        for entry in data["content"]:
            for number, item in enumerate(re.findall(r"^\(\w+\) (.+)$", entry["markdown"], re.M), start=1):
                found.append({"ref": f"1({number})", "instruction": "Solve the following equation.",
                              "item": item, "topic": entry["topic"], "page": entry["page"],
                              "difficulty": ("easy", "medium", "hard")[(number - 1) // 2 % 3]})
        return {"items": found}

    def _vary(self, data):
        out = []
        for task in data["tasks"]:
            self.counter += 1
            n = self.counter
            kind = data["types"][n % len(data["types"])]
            entry = {"id": task["id"], "type": kind, "item": f"$x + {n} = {3 * n}$",
                     "answer": f"x = {2 * n}", "answer_values": [str(2 * n)],
                     "solution_steps": ["Subtract from both sides."]}
            if kind == "mcq":
                entry["options"] = [str(2 * n), str(2 * n + 1), str(2 * n + 2), str(2 * n + 3)]
                entry["correct_option"] = 0
            out.append(entry)
        return {"items": out}

    def _solve(self, data):
        return {"items": [{"id": q["id"], **self._solve_one(q)} for q in data["questions"]]}

    def _solve_one(self, data):
        found = re.search(r"x \+ (\d+) = (\d+)", data["text"])
        if not found:
            return {"solvable": False}
        a, b = int(found[1]), int(found[2])
        out = {"answer": f"x = {b - a}", "answer_values": [str(b - a)],
               "check": {"kind": "solve", "expression": f"x + {a} = {b}", "variable": "x"}}
        if data.get("options"):
            out["correct_option"] = data["options"].index(str(b - a)) if str(b - a) in data["options"] else None
        return out
