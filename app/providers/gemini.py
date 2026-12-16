import base64
import json
import logging
import time

import httpx

from .base import ProviderError, build_prompt, note_used, parse_json, repair_latex

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
log = logging.getLogger("uvicorn.error")  # shows in the run.sh terminal

JOBS = {"extract": "read", "exercises": "write", "vary": "write", "solve": "check"}

# Statuses where another model may well succeed: busy, rate limited, failing or not found.
SWITCHABLE = {404, 429, 500, 502, 503, 504}
COOLDOWN_SECONDS = 90
RETRY_WAIT_SECONDS = 10

class _TryNext(Exception):
    pass


class GeminiProvider:
    def __init__(self, api_key: str, orders: dict[str, tuple[str, ...]],
                 client: httpx.Client | None = None, rounds: int = 2):
        self.api_key = api_key
        self.orders = orders  # job -> models, best first
        self.rounds = rounds  # passes over the models before giving up
        self.client = client or httpx.Client(timeout=120)
        self.resting: dict[str, float] = {}  # model -> time until which it is tried last

    def models_for(self, job: str) -> list[str]:
        now = time.monotonic()
        return sorted(self.orders[job], key=lambda m: self.resting.get(m, 0) > now)  # stable sort

    def generate_json(self, task, instructions, data, schema, image=None):
        if not self.api_key:
            raise ProviderError("GEMINI_API_KEY is not set. Add it to .env, or set MASHQ_PROVIDER=fake.")
        prompt = build_prompt(instructions, data, schema)
        parts = [{"text": prompt}]
        body = {"contents": [{"parts": parts}],
                "generationConfig": {"responseMimeType": "application/json"}}
        if image:
            parts.insert(0, {"inline_data": {"mime_type": "image/jpeg",
                                             "data": base64.b64encode(image).decode()}})
            # Small marks such as minus signs are lost at the default resolution.
            body["generationConfig"]["mediaResolution"] = "MEDIA_RESOLUTION_HIGH"

        problems: dict[str, str] = {}
        resting = [m for m in self.orders[JOBS[task]] if self.resting.get(m, 0) > time.monotonic()]
        if self.rounds == 1 and len(resting) == len(self.orders[JOBS[task]]):
            raise ProviderError("All Gemini models failed a moment ago.")
        for round_number in range(self.rounds):
            if round_number:
                time.sleep(RETRY_WAIT_SECONDS)
            for model in self.models_for(JOBS[task]):
                try:
                    return self._ask(body, model)
                except _TryNext as exc:
                    problems[model] = str(exc)
                    self.resting[model] = time.monotonic() + COOLDOWN_SECONDS
                    log.warning("Gemini %s %s. Trying the next model.", model, exc)
        summary = "; ".join(f"{model} {why}" for model, why in problems.items())
        raise ProviderError(f"No Gemini model could answer ({summary}). Try again in a few minutes.")

    def _ask(self, body: dict, model: str) -> dict:
        try:
            response = self.client.post(URL.format(model=model), json=body,
                                        headers={"x-goog-api-key": self.api_key})
        except httpx.TimeoutException as exc:
            raise _TryNext("did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise _TryNext("could not be reached") from exc
        if response.status_code != 200:
            try:
                detail = response.json()["error"]["message"][:300]
            except (ValueError, KeyError, TypeError):
                detail = ""
            if response.status_code in SWITCHABLE:
                raise _TryNext(f"returned error {response.status_code}")
            # A bad key or request would fail on every model.
            raise ProviderError(f"Gemini API error {response.status_code}. {detail}".strip())
        try:
            candidate = response.json()["candidates"][0]
            text = "".join(p.get("text", "") for p in candidate["content"]["parts"] if not p.get("thought"))
            result = parse_json(text)
            if not isinstance(result, dict):
                raise ValueError("not an object")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise _TryNext("returned an unusable reply") from exc
        note_used(f"{model} (Gemini)")
        return repair_latex(result)
