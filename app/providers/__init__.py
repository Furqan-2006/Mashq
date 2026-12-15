from .base import Provider, ProviderError, TooLarge, ask_in_parts
from .chain import ChainProvider
from .fake import FakeProvider
from .gemini import GeminiProvider
from .openai_compatible import OpenAICompatibleProvider


def make_provider(settings) -> Provider:
    """The first provider in the order answers; the rest take over when it fails or is rate limited.

    nvidia: Nemotron, then Gemini, then backups. gemini: Gemini, Nemotron, backups.
    backup: backups, Gemini, Nemotron. A provider without a key is left out.
    """
    if settings.provider == "fake":
        return FakeProvider()
    if settings.provider not in ("nvidia", "gemini", "backup"):
        raise ValueError(f"Unknown MASHQ_PROVIDER: {settings.provider}")
    backups = [OpenAICompatibleProvider(**backup) for backup in settings.backups]
    nvidia = []
    if settings.nvidia:
        # Thinking is on only for checking answers. A long reply limit stops page text being cut off.
        nvidia = [OpenAICompatibleProvider(**settings.nvidia, max_tokens=16384, thinking=True,
                                           max_waits=0 if settings.api_key or backups else 2)]
    others = nvidia + backups
    gemini = [GeminiProvider(settings.api_key, settings.models, rounds=1 if others else 2)]
    if others and not settings.api_key:
        gemini = []  # without a key it could only fail
    order = {"nvidia": nvidia + gemini + backups, "gemini": gemini + nvidia + backups,
             "backup": backups + gemini + nvidia}[settings.provider]
    return order[0] if len(order) == 1 else ChainProvider(order)
