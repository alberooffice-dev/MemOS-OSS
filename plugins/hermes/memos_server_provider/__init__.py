"""MemOS server-backed memory provider for hermes-agent.

The Hermes plugin loader accepts either an exported class or a module-level
instance. Both are provided: ``MemosServerProvider`` for hosts that construct
their own (and for tests, which inject a fake client), and ``provider`` for
hosts that expect a ready instance.

Constructing the instance at import time is safe — ``__init__`` only reads
environment variables and builds a client object; no connection is opened until
``initialize()`` calls ``whoami``.
"""

from .client import AgentApiClient, MemosError
from .provider import PLUGIN_ID, MemosServerProvider


__all__ = [
    "PLUGIN_ID",
    "AgentApiClient",
    "MemosError",
    "MemosServerProvider",
    "provider",
]

provider = MemosServerProvider()
