"""Give every client the server's voice-engine and AI settings as its own.

Run by both rollout scripts, in one transaction, for clients without a voice-engine
key. The version before used the server's values for every client; the next one reads
only the client's own. Keys and webhook secrets are stored encrypted. Prints one line
for the summary, or on failure what is missing.
"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.encryption import EncryptionError, decrypt, encrypt

_CLIENTS = text(
    "SELECT s.id, c.slug, s.webhook_secret, s.default_from_number,"
    " s.analysis_llm_provider, s.analysis_llm_api_key_enc,"
    " s.settings->>'transcript_language' AS transcript_language"
    " FROM client_config s JOIN clients c ON c.id = s.client_id"
    " WHERE s.voice_engine_api_key_enc IS NULL ORDER BY c.slug FOR UPDATE OF s"
)
# Settings with a starting value: replaced only by what the server was given.
_OPTIONAL = {
    "VOICE_ENGINE_TIMEOUT_SECONDS": ("voice_engine_timeout_seconds", float),
    "VOICE_ENGINE_MAX_ATTEMPTS": ("voice_engine_max_attempts", int),
    "VOICE_ENGINE_RETRY_DELAY_SECONDS": ("voice_engine_retry_delay_seconds", float),
    "VALIDATE_AGENT_VARIABLES": (
        "validate_agent_variables",
        lambda value: value.lower() in {"1", "true", "yes", "on", "t", "y"},
    ),
}


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _own_ai_key(stored: str | None, encryption_key: str) -> bool:
    """Whether the client's own AI key is usable; the server's was used when not."""
    if not stored:
        return False
    try:
        decrypt(stored, encryption_key)
    except EncryptionError:
        return False
    return True


async def main() -> None:
    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.begin() as connection:
            print(await _fill(connection))
    finally:
        await engine.dispose()


async def _fill(connection: Any) -> str:
    clients = (await connection.execute(_CLIENTS)).all()
    if not clients:
        return "already done"
    names = ", ".join(client.slug for client in clients)

    encryption_key, voice_key = _env("ENCRYPTION_KEY"), _env("VOICE_ENGINE_API_KEY")
    if not encryption_key:
        sys.exit("ENCRYPTION_KEY is not set: README.md says how to make one")
    if not voice_key:
        sys.exit(f"no VOICE_ENGINE_API_KEY for: {names}")
    try:
        encrypt("test", encryption_key)
    except EncryptionError:
        sys.exit("ENCRYPTION_KEY is not a valid key: README.md says how to make one")

    shared: dict[str, Any] = {
        column: convert(_env(name))
        for name, (column, convert) in _OPTIONAL.items()
        if _env(name)
    }
    unrefined: list[str] = []
    for client in clients:
        values = {
            **shared,
            "voice_engine_api_key_enc": encrypt(voice_key, encryption_key),
        }
        if client.webhook_secret:
            values["webhook_secret_enc"] = encrypt(
                client.webhook_secret, encryption_key
            )
        if not client.default_from_number and _env("VOICE_DEFAULT_FROM_NUMBER"):
            values["default_from_number"] = _env("VOICE_DEFAULT_FROM_NUMBER")
        if not _own_ai_key(client.analysis_llm_api_key_enc, encryption_key):
            name = f"{client.analysis_llm_provider.upper()}_API_KEY"
            if not _env(name):
                sys.exit(f"{client.slug} has no AI key of its own and no {name} is set")
            values["analysis_llm_api_key_enc"] = encrypt(_env(name), encryption_key)
        if _env("GOOGLE_API_KEY"):
            values["google_api_key_enc"] = encrypt(
                _env("GOOGLE_API_KEY"), encryption_key
            )
        elif client.transcript_language:
            unrefined.append(client.slug)
        assignments = ", ".join(f"{column} = :{column}" for column in values)
        await connection.execute(
            text(f"UPDATE client_config SET {assignments} WHERE id = :id"),
            {**values, "id": client.id},
        )
    if unrefined:
        names += "; no GOOGLE_API_KEY, so no refined transcripts for: " + ", ".join(
            unrefined
        )
    return f"APPLIED: {names}"


asyncio.run(main())
