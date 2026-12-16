"""A pool of OpenRouter models for each job, best first.

A model that fails (busy, rate limited, timed out, wants payment) rests for a while, so the
next calls go straight to the models that are answering. Any model id that OpenRouter lists
can be put in a pool.
"""
import logging
import threading
import time

from .base import NotSupported, ProviderError, TooLarge
from .openai_compatible import OpenAICompatibleProvider

log = logging.getLogger("uvicorn.error")

JOBS = {"extract": "read", "exercises": "write", "vary": "write", "solve": "check"}
REST_SECONDS = 300  # a failing model is left alone this long
PAYMENT_REST_SECONDS = 3600  # a model that wants payment will not stop wanting it soon
OPENROUTER_URL = "https://openrouter.ai/api/v1"

# Best first. Free models seen on OpenRouter that accept what the job needs; ids change often,
# so MASHQ_POOL_READ, MASHQ_POOL_WRITE and MASHQ_POOL_CHECK replace these lists.
# read: must accept images, and only models tested on real pages belong first.
# write: quick, good at following the JSON format. check: the strongest reasoners.
DEFAULT_POOLS = {
    "read": ("nvidia/nemotron-3.5-super-vl:free",),
    "write": ("z-ai/glm-5.3:free", "nvidia/nemotron-3.5-super-vl:free", "google/gemma-4-31b-it:free",
              "nvidia/nemotron-3-ultra-550b-a55b:free"),
    "check": ("nvidia/nemotron-3-ultra-550b-a55b:free", "z-ai/glm-5.3:free",
              "nvidia/nemotron-3.5-super-vl:free", "google/gemma-4-31b-it:free"),
}


class PoolProvider:
    def __init__(self, api_key: str, pools: dict[str, tuple[str, ...]], base_url: str = OPENROUTER_URL,
                 client=None, rest: float = REST_SECONDS, **options):
        self.name = "openrouter.ai pool"
        self.rest = rest
        self.pools = {}
        for job, models in pools.items():
            # One provider per model: it answers every job with that one model, and gives up at
            # once on a rate limit so the next model in the pool can answer.
            self.pools[job] = [(model, OpenAICompatibleProvider(
                base_url, api_key, model, read_model=model, check_model=model, max_waits=0,
                client=client, **options)) for model in dict.fromkeys(models)]
        self.resting_until: dict[str, float] = {}
        self.lock = threading.Lock()

    def _order(self, job: str) -> list:
        """Models whose rest is over first (in pool order), then the others, soonest back first."""
        now = time.monotonic()
        with self.lock:
            until = dict(self.resting_until)
        ready = [m for m in self.pools[job] if until.get(m[0], 0) <= now]
        resting = sorted((m for m in self.pools[job] if until.get(m[0], 0) > now),
                         key=lambda m: until[m[0]])
        return ready + resting  # a resting model is still better than giving up

    def _rest(self, model: str, seconds: float) -> None:
        with self.lock:
            self.resting_until[model] = time.monotonic() + seconds

    def generate_json(self, task, instructions, data, schema, image=None):
        job = JOBS.get(task, "write")
        if not self.pools.get(job):
            raise NotSupported(f"{self.name} has no models for {job}ing")
        failures, kind = [], ProviderError
        for model, provider in self._order(job):
            try:
                reply = provider.generate_json(task, instructions, data, schema, image)
                log.info("%s answered %s", model, task)
                return reply
            except TooLarge as exc:
                kind = TooLarge  # this model's limit; the next may take it, and parts may too
                failures.append(str(exc))
            except ProviderError as exc:
                failures.append(str(exc))
                self._rest(model, PAYMENT_REST_SECONDS if "wants payment" in str(exc) else self.rest)
                log.warning("%s", exc)
        raise kind("; ".join(failures))
