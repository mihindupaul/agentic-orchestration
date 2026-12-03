"""Known rack types. A cell's deck says which one stands in each bay (`cells/<cell>/deck.py`)."""

from __future__ import annotations

from ..labware import RackType

SBS96 = RackType("sbs96", rows=8, cols=12, pitch=9.0)  # SBS footprint, 96 wells

RACK_TYPES = {r.name: r for r in (SBS96,)}
