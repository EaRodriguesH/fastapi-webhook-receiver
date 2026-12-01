from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    webhook_secret: str
    database_url: str = "sqlite:///./webhooks.db"
    signature_tolerance_seconds: int = 300
    default_max_attempts: int = 3
    retry_base_delay_seconds: int = 30

    def __post_init__(self) -> None:
        if not self.webhook_secret or not self.webhook_secret.strip():
            raise ValueError("WEBHOOK_SECRET must be set to a non-empty value.")

    @classmethod
    def from_env(cls) -> Settings:
        secret = os.getenv("WEBHOOK_SECRET", "").strip()
        if not secret:
            raise ValueError(
                "WEBHOOK_SECRET environment variable is required and cannot be empty."
            )
        return cls(
            webhook_secret=secret,
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            signature_tolerance_seconds=int(
                os.getenv("WEBHOOK_TOLERANCE_SECONDS", str(cls.signature_tolerance_seconds))
            ),
            default_max_attempts=int(
                os.getenv("WEBHOOK_MAX_ATTEMPTS", str(cls.default_max_attempts))
            ),
            retry_base_delay_seconds=int(
                os.getenv("WEBHOOK_RETRY_BASE_DELAY_SECONDS", str(cls.retry_base_delay_seconds))
            ),
        )
