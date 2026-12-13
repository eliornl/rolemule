"""
Conftest for workflow unit tests.

Stubs GCP packages (Pub/Sub) before workflow modules import them.
"""

import sys
from unittest.mock import MagicMock

_GCP_STUBS = [
    "google.cloud.pubsub_v1",
]
for _mod in _GCP_STUBS:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()
