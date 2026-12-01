from __future__ import annotations

import hashlib
import hmac
import time


class SignatureValidationError(ValueError):
    """Raised when webhook HMAC signature or timestamp is missing, expired, or invalid."""


def compute_signature(secret: str, timestamp: str, raw_body: bytes) -> str:
    signed_payload = f"{timestamp}.".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(
    *,
    secret: str,
    signature_header: str | None,
    timestamp_header: str | None,
    raw_body: bytes,
    tolerance_seconds: int = 300,
    now_epoch: float | None = None,
) -> None:
    if not signature_header or not timestamp_header:
        raise SignatureValidationError("Missing webhook signature or timestamp header.")

    try:
        ts_value = int(timestamp_header)
    except ValueError as exc:
        raise SignatureValidationError("Invalid webhook timestamp header.") from exc

    current_ts = int(now_epoch if now_epoch is not None else time.time())
    if abs(current_ts - ts_value) > tolerance_seconds:
        raise SignatureValidationError("Webhook timestamp outside allowed tolerance window.")

    expected = compute_signature(secret, timestamp_header, raw_body)
    if not hmac.compare_digest(expected, signature_header.strip()):
        raise SignatureValidationError("Invalid webhook HMAC signature.")
