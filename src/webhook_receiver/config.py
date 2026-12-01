from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///./webhooks.db"
    webhook_secret: str = "local-dev-secret-change-me"
    signature_tolerance_seconds: int = 300
    default_max_attempts: int = 3
    retry_base_delay_seconds: int = 30

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            webhook_secret=os.getenv("WEBHOOK_SECRET", cls.webhook_secret),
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
