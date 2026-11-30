from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _fresh_fibon_credit() -> Iterator[None]:
    """Each test starts with empty in-memory wallets and default platform settings."""
    from edgemint.billing.customer_fibon_store import memory_store
    from edgemint.billing.platform_settings import reset_memory_settings

    memory_store.reset()
    reset_memory_settings()
    yield
    memory_store.reset()
    reset_memory_settings()
