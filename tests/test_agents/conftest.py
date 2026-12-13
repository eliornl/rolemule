"""
Conftest for agent unit tests.

Stubs GCP infrastructure modules that are not installed in the local dev/CI
environment (Pub/Sub, etc.) so agent unit tests can run without
a GCP project or credentials.

This file is intentionally minimal — agent unit tests mock the Gemini client
directly and have no other infrastructure dependencies.
"""

import sys
from unittest.mock import MagicMock

# Stub unavailable GCP packages BEFORE any agent module is imported.
_GCP_STUBS = [
    "google.cloud.pubsub_v1",
]
for _mod in _GCP_STUBS:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()
