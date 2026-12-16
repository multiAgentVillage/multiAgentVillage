"""Shared framework-free error types used across modules."""


class RequestConflict(ValueError):
    """The same request_id / resource_id was already submitted with a different intent."""
