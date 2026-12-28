"""Pytest configuration guaranteeing clean-checkout hermetic offline runs (no .env required)."""

from __future__ import annotations

import os

os.environ.setdefault("AGENTTRUST_MODEL_MODE", "test")
os.environ.setdefault("AGENTTRUST_DEMO_MODE", "true")
