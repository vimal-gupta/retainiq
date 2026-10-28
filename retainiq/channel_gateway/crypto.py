"""Authenticated encryption for channel credentials at rest (Fernet; several keys allow rotation: the first encrypts, all decrypt).

The key lives only in the environment (CHANNEL_SECRET_KEY, comma-separated for rotation). Without it nothing can be connected, and
nothing is ever stored in the clear.
"""
import json
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class ConfigError(Exception):
    pass


class SecretBox:
    def __init__(self, keys: list[str]):
        try:
            self._f = MultiFernet([Fernet(k.strip().encode()) for k in keys if k.strip()])
        except (ValueError, TypeError) as e:
            raise ConfigError("CHANNEL_SECRET_KEY must be one or more Fernet keys (python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())').") from e

    @classmethod
    def from_env(cls) -> "SecretBox | None":
        raw = os.environ.get("CHANNEL_SECRET_KEY", "")
        return cls(raw.split(",")) if raw.strip() else None

    def encrypt(self, data: dict) -> str:
        return self._f.encrypt(json.dumps(data, separators=(",", ":")).encode()).decode()

    def decrypt(self, token: str) -> dict:
        try:
            return json.loads(self._f.decrypt(token.encode()))
        except (InvalidToken, ValueError) as e:
            raise ConfigError("Stored credentials cannot be decrypted with the configured key.") from e
