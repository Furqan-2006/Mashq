from .base import Provider, ProviderError, TooLarge, ask_in_parts
from .chain import ChainProvider
from .fake import FakeProvider
from .gemini import GeminiProvider
from .openai_compatible import OpenAICompatibleProvider


def make_provider(settings) -> Provider:
    if settings.provider == "fake":
        return FakeProvider()
    if settings.provider not in ("gemini", "backup"):
        raise ValueError(f"Unknown MASHQ_PROVIDER: {settings.provider}")
    backups = [OpenAICompatibleProvider(**backup) for backup in settings.backups]
    gemini = GeminiProvider(settings.api_key, settings.models, rounds=1 if backups else 2)
    if not backups:
        return gemini
    return ChainProvider([*backups, gemini] if settings.provider == "backup" else [gemini, *backups])
