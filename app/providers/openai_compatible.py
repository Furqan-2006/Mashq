"""Any service with an OpenAI-style /chat/completions endpoint (Groq, OpenRouter and others)."""
import base64
import logging
import re
import time
from urllib.parse import urlsplit

import httpx

from .base import ProviderError, TooLarge, build_prompt, parse_json, repair_latex

log = logging.getLogger("uvicorn.error")
MAX_WAIT_SECONDS = 65  # free plans count per minute
MAX_WAITS = 4


class OpenAICompatibleProvider:
    def __init__(self, base_url: str, api_key: str, model: str, read_model: str = "",
                 client: httpx.Client | None = None, check_model: str = "", max_tokens: int = 0,
                 thinking: bool = False, max_waits: int = MAX_WAITS):
        parts = urlsplit(base_url)
        # The key and page images must not cross a network unencrypted.
        if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1"):
            raise ValueError(f"Backup URL must start with https://: {base_url}")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.name = parts.hostname
        self.api_key = api_key
        self.model = model
        self.read_model = read_model  # empty: this service does not read pages
        self.check_model = check_model or model  # the second solver
        self.max_tokens = max_tokens  # 0: the service's default, which may be short
        self.thinking = thinking  # reasoning is switched on only for solving (Nemotron style)
        self.max_waits = max_waits  # 0: fail at once on a rate limit, so the next provider answers
        self.client = client or httpx.Client(timeout=150)

    def generate_json(self, task, instructions, data, schema, image=None):
        if image and not self.read_model:
            # A weak reader invents numbers without saying so, so reading is opt-in.
            raise ProviderError(f"{self.name} is not set up to read pages")
        content = [{"type": "text", "text": build_prompt(instructions, data, schema)}]
        model = self.check_model if task == "solve" else self.model
        if image:
            model = self.read_model
            url = "data:image/jpeg;base64," + base64.b64encode(image).decode()
            content.append({"type": "image_url", "image_url": {"url": url}})
        body = {"model": model, "messages": [{"role": "user", "content": content}],
                "response_format": {"type": "json_object"}}
        if "gpt-oss" in model:
            # Hidden reasoning counts against the reply limit; only solving needs much of it.
            body["reasoning_effort"] = "medium" if task == "solve" else "low"
        if self.thinking:
            body["chat_template_kwargs"] = {"enable_thinking": task == "solve"}
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        response = self._post(body)
        if response.status_code == 400 and not _too_large(response):  # an option not accepted
            del body["response_format"]
            body.pop("chat_template_kwargs", None)
            response = self._post(body)
        if _too_large(response):
            raise TooLarge(f"{self.name}: the request is too large for {model}")
        if response.status_code != 200:
            raise ProviderError(f"{self.name} returned error {response.status_code} for {model}")
        try:
            choice = response.json()["choices"][0]
            if choice.get("finish_reason") == "length":  # cut off: ask for less at a time
                raise TooLarge(f"{self.name}: the reply from {model} was cut off")
            text = choice["message"]["content"] or ""
            # Tolerate reasoning, a code fence or a sentence around the object.
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
            result = parse_json(text[text.index("{"): text.rindex("}") + 1])
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise ProviderError(f"{self.name} returned an unusable reply from {model}") from exc
        return repair_latex(result)

    def _post(self, body: dict) -> httpx.Response:
        for attempt in range(self.max_waits + 1):
            try:
                response = self.client.post(self.url, json=body,
                                            headers={"Authorization": f"Bearer {self.api_key}"})
            except httpx.HTTPError as exc:
                raise ProviderError(f"{self.name} could not be reached ({type(exc).__name__})") from exc
            wait = _retry_after(response)
            if response.status_code != 429 or _too_large(response) or wait is None or attempt == self.max_waits:
                break
            log.warning("%s asks to wait %.0f seconds", self.name, wait)
            time.sleep(wait)
        return response


def _too_large(response: httpx.Response) -> bool:
    if response.status_code == 413:
        return True
    return response.status_code in (400, 429) and "too large" in response.text.lower()


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds the server asks us to wait, if that is short enough to be worth it."""
    try:
        seconds = float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None
    return seconds if 0 <= seconds <= MAX_WAIT_SECONDS else None
