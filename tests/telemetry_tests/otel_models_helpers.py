"""Shared raw-dict builders for the OTLP model test modules."""

__all__ = ["_attr_dict", "_resource_dict"]


# ---------------------------------------------------------------------------
# Shared fixture helpers — plain functions that always return a fresh dict so
# tests that mutate dicts cannot pollute each other.
# ---------------------------------------------------------------------------


def _attr_dict(key: str, **value_fields) -> dict:
    """Build a raw OTLP attribute dict."""
    return {"key": key, "value": value_fields}


def _resource_dict(*attrs) -> dict:
    """Build a raw OTLP resource dict with the given attribute dicts."""
    return {"attributes": list(attrs)}
