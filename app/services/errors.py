from __future__ import annotations

from typing import Any


class FusionError(Exception):
    """Base error for the fusion service."""

    code: str = "fusion_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.extra = extra or {}
        if code is not None:
            self.code = code


class NotFoundError(FusionError):
    code = "not_found"


class ConflictError(FusionError):
    code = "conflict"


class ValidationError(FusionError):
    code = "validation_error"
