"""Fake Drive v3 service for testing: records every call, serves queued responses.

No network, no credentials. ``calls`` holds ``(resource.method, kwargs)`` tuples
in call order so tests can assert on exact request arguments.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class _Request:
    response: Any

    def execute(self) -> Any:
        return self.response


@dataclass
class _Resource:
    service: FakeDriveService
    name: str

    def __getattr__(self, method: str) -> Any:
        def call(**kwargs: Any) -> _Request:
            self.service.calls.append((f"{self.name}.{method}", kwargs))
            return _Request(self.service.respond(f"{self.name}.{method}"))

        return call


@dataclass
class FakeDriveService:
    """Stand-in for ``build("drive", "v3")``.

    ``responses`` maps ``"files.list"`` etc. to a queue of response dicts; the
    last one repeats once the queue is down to one entry.
    """

    responses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def respond(self, key: str) -> dict[str, Any]:
        queue = self.responses.get(key)
        if not queue:
            return {}
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def files(self) -> _Resource:
        return _Resource(self, "files")

    def permissions(self) -> _Resource:
        return _Resource(self, "permissions")

    def calls_to(self, key: str) -> list[dict[str, Any]]:
        return [kwargs for name, kwargs in self.calls if name == key]


def drive_file(file_id: str = "F1", name: str = "a.pdf", **extra: Any) -> dict[str, Any]:
    """A Drive file resource as the API returns it."""
    return {
        "id": file_id,
        "name": name,
        "mimeType": extra.pop("mimeType", "application/pdf"),
        "webViewLink": f"https://drive.example/view/{file_id}",
        **extra,
    }
