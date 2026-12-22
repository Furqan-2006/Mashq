"""Any service with an OpenAI-style /chat/completions endpoint (Groq, OpenRouter and others)."""
import base64
import logging
import re
import time
from urllib.parse import urlsplit

import httpx

from .base import NotSupported, ProviderError, TooLarge, build_prompt, note_used, parse_json, repair_latex

log = logging.getLogger("uvicorn.error")
MAX_WAIT_SECONDS = 65  # free plans count per minute
MAX_WAITS = 4
DEADLINE_SECONDS = 120  # for one whole reply


class OpenAICompatibleProvider:
    def __init__(self, base_url: str, api_key: str, model: str, read_model: str = "",
                 client: httpx.Client | None = None, check_model: str = "", max_tokens: int = 0,
                 thinking: bool = False, max_waits: int = MAX_WAITS, deadline: float = 0):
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
        self.deadline = deadline  # 0: DEADLINE_SECONDS; a model on this computer needs longer
        self.client = client or httpx.Client(timeout=max(150, deadline))

    def generate_json(self, task, instructions, data, schema, image=None):
        if image and not self.read_model:
            # A weak reader invents numbers without saying so, so reading is opt-in.
            raise NotSupported(f"{self.name} is not set up to read pages")
        model = self.check_model if task == "solve" else self.model
        if not image and not model:
            raise NotSupported(f"{self.name} is not set up to write or check")
        content = [{"type": "text", "text": build_prompt(instructions, data, schema)}]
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
        if self.name == "openrouter.ai":
            # Long hidden reasoning made page reads slow and incomplete. Only solving needs it.
            body["reasoning"] = {"effort": "low"} if task == "solve" else {"enabled": False}
        response = self._post(body)
        if response.status_code == 400 and not _too_large(response):  # an option not accepted
            if body.get("reasoning") == {"enabled": False} and "reasoning" in response.text.lower():
                body["reasoning"] = {"effort": "low"}  # some models cannot run without reasoning
            else:
                body.pop("response_format", None)
                body.pop("chat_template_kwargs", None)
            response = self._post(body)
            if response.status_code == 400 and not _too_large(response) and "response_format" in body:
                del body["response_format"]
                response = self._post(body)
        if _too_large(response):
            raise TooLarge(f"{self.name}: the request is too large for {model}")
        if response.status_code == 402:
            hint = " (free OpenRouter models end in :free)" if self.name == "openrouter.ai" else ""
            raise ProviderError(f"{self.name} wants payment for {model}{hint}")
        if response.status_code != 200:
            raise ProviderError(f"{self.name} returned error {response.status_code} for {model}"
                                f"{_reason(response)}")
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
        note_used(_label(self.name, model))
        return repair_latex(result)

    def _send(self, body: dict) -> httpx.Response:
        """Post with a limit on the total time.

        Some services keep a slow connection alive with blank bytes, so a read timeout
        alone never ends it.
        """
        started = time.monotonic()
        headers = {"Authorization": f"Bearer {self.api_key}"}
        with self.client.stream("POST", self.url, json=body, headers=headers) as response:
            chunks = []
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                if time.monotonic() - started > (self.deadline or DEADLINE_SECONDS):
                    raise httpx.ReadTimeout("reply took too long", request=response.request)
        # The body is already decompressed, so only the waiting hint is carried over.
        kept = {k: v for k, v in response.headers.items() if k.lower() == "retry-after"}
        return httpx.Response(response.status_code, headers=kept, content=b"".join(chunks))

    def _post(self, body: dict) -> httpx.Response:
        for attempt in range(self.max_waits + 1):
            try:
                response = self._send(body)
            except httpx.HTTPError as exc:
                raise ProviderError(f"{self.name} could not be reached ({type(exc).__name__})") from exc
            wait = _retry_after(response)
            if response.status_code != 429 or _too_large(response) or wait is None or attempt == self.max_waits:
                break
            log.warning("%s asks to wait %.0f seconds", self.name, wait)
            time.sleep(wait)
        return response


def _label(host: str, model: str) -> str:
    return f"{model} on this computer" if host in ("localhost", "127.0.0.1") else f"{model} ({host})"


def _too_large(response: httpx.Response) -> bool:
    if response.status_code == 413:
        return True
    text = response.text.lower()
    return response.status_code in (400, 429) and ("too large" in text or "exceeds the available context" in text
                                                   or "context length" in text or "context_length" in text)


def _reason(response: httpx.Response) -> str:
    """The service's own explanation, shortened: it is what tells a 400 from another 400."""
    try:
        error = response.json()["error"]
        message = error["message"] if isinstance(error, dict) else error
    except (ValueError, KeyError, TypeError):
        message = response.text
    message = " ".join(str(message).split())[:200]
    return f" ({message})" if message else ""


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds the server asks us to wait, if that is short enough to be worth it."""
    try:
        seconds = float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None
    return seconds if 0 <= seconds <= MAX_WAIT_SECONDS else None
