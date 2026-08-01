from __future__ import annotations


class FusionError(Exception):
    """Base error for the fusion service."""


class NotFoundError(FusionError):
    pass


class ConflictError(FusionError):
    pass


class ValidationError(FusionError):
    pass
