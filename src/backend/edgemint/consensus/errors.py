from __future__ import annotations


class ConsensusError(Exception):
    """A consensus rule rejected the operation. ``code`` is stable for callers and tests."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail
