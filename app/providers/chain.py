"""Try providers in order until one answers."""
import logging

from .base import NotSupported, ProviderError, TooLarge

log = logging.getLogger("uvicorn.error")


class ChainProvider:
    def __init__(self, providers: list):
        self.providers = providers

    def generate_json(self, task, instructions, data, schema, image=None):
        failures, kind = [], ProviderError
        for provider in self.providers:
            try:
                return provider.generate_json(task, instructions, data, schema, image)
            except NotSupported as exc:
                failures.append(str(exc))
            except ProviderError as exc:
                failures.append(str(exc))
                if isinstance(exc, TooLarge):
                    kind = TooLarge  # smaller requests may get through
                log.warning("%s", exc)
        raise kind("No provider could answer. " + " | ".join(failures))


class SplitProvider:
    """Reading pages and every other job each have their own order of providers."""

    def __init__(self, reading, other):
        self.reading, self.other = reading, other

    def generate_json(self, task, instructions, data, schema, image=None):
        provider = self.reading if task == "extract" else self.other
        return provider.generate_json(task, instructions, data, schema, image)
