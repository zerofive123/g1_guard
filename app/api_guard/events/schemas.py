"""What the gate system posts."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[3]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from typing import Literal

from pydantic import BaseModel, Field


class GateEvent(BaseModel):
    """denied_access: someone was refused at gate_id. cleared: that gate is clear again."""

    type: Literal["denied_access", "cleared"]
    gate_id: str = Field(min_length=1, max_length=64)
    # The gate system's own id, so a repeated delivery is recognised; one is made when absent.
    event_id: str | None = Field(default=None, max_length=128)
    detail: str = Field(default="", max_length=500)
