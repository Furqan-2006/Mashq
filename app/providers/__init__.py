from .base import Provider, ProviderError, TooLarge, ask_in_parts, last_used
from .chain import ChainProvider, SplitProvider
from .fake import FakeProvider
from .gemini import GeminiProvider
from .openai_compatible import OpenAICompatibleProvider
from .pool import PoolProvider


def make_provider(settings) -> Provider:
    """The first provider in the order answers; the rest take over when it fails or is rate limited.

    nvidia: Nemotron, then Gemini, then backups. gemini: Gemini, Nemotron, backups.
    backup: backups, Gemini, Nemotron. local: this computer's model first. hybrid: this computer reads pages, the cloud does the rest. A provider without a key is left out.
    """
    if settings.provider == "fake":
        return FakeProvider()
    if settings.provider not in ("nvidia", "gemini", "backup", "local", "hybrid"):
        raise ValueError(f"Unknown MASHQ_PROVIDER: {settings.provider}")
    backups = [OpenAICompatibleProvider(**backup) for backup in settings.backups]
    if settings.openrouter:
        backups.append(PoolProvider(**settings.openrouter))  # after the other backups
    nvidia = []
    if settings.nvidia:
        # Thinking is on only for checking answers. A long reply limit stops page text being cut off.
        nvidia = [OpenAICompatibleProvider(**settings.nvidia, max_tokens=16384, thinking=True,
                                           max_waits=0 if settings.api_key or backups else 2)]
    # Local models are slow here but never rate limited, so they come last, unless chosen first.
    local = [OpenAICompatibleProvider(**settings.local)] if settings.local else []
    if settings.provider == "local" and not local:
        raise ValueError("MASHQ_PROVIDER=local needs MASHQ_LOCAL_READ_MODEL and MASHQ_LOCAL_READS=1 or MASHQ_LOCAL_WRITES=1")
    others = nvidia + backups + local
    gemini = [GeminiProvider(settings.api_key, settings.models, rounds=1 if others else 2)]
    if others and not settings.api_key:
        gemini = []  # without a key it could only fail
    def chain(order):
        return order[0] if len(order) == 1 else ChainProvider(order)

    if settings.provider == "hybrid" and settings.local and settings.local["read_model"]:
        # Pages are read on this computer; writing and checking use the cloud, which is quicker.
        # Each side falls back to the other if its own providers fail.
        cloud = backups + gemini + nvidia
        return SplitProvider(chain(local + cloud), chain(cloud + local))
    order = {"nvidia": nvidia + gemini + backups + local, "gemini": gemini + nvidia + backups + local,
             "backup": backups + gemini + nvidia + local,
             "local": local + backups + nvidia + gemini,
             "hybrid": backups + gemini + nvidia + local}[settings.provider]  # without a local reader: all cloud
    return chain(order)
