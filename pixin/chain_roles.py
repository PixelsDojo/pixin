"""Shared helpers for the model chain by role. Standard library only.

Roles (providers.json "roles"): chat (what Hermes answers you with: NVIDIA first, then Gemini, then the best others, never the Llama family), writer (night posts), checker (the second
reader: a strong model on a DIFFERENT provider than the writer), reader (the AMA transcript parts, spread over the providers with the biggest free allowance).
The time limit below is how long a model gets for the probe's REAL-SIZE request (real_test.py)."""
import os
import re

CHAT_STALE_DEFAULT = 45


def _int_env(name, default):
    try:
        n = int(os.environ.get(name, ""))
        return n if n > 0 else default
    except ValueError:
        return default


def chat_stale_seconds():
    """How long a model gets to answer the probe's real-size request (PIXIN_CHAT_STALE_SECONDS, default 45)."""
    return _int_env("PIXIN_CHAT_STALE_SECONDS", CHAT_STALE_DEFAULT)


CHAT_MAX_SECONDS_DEFAULT = 15


def chat_max_ms():
    """A model whose real-size answer took longer than this is not in the CHAT list (PIXIN_CHAT_MAX_SECONDS, default 15)."""
    return _int_env("PIXIN_CHAT_MAX_SECONDS", CHAT_MAX_SECONDS_DEFAULT) * 1000


def excluded(model_id, patterns):
    return any(re.search(p, str(model_id or ""), re.I) for p in (patterns or []))
