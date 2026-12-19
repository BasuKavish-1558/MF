"""Re-export of :mod:`viz.palette` (the palette moved to ``viz`` in L8; L7 imports keep working)."""

from __future__ import annotations

from viz.palette import (
    AREA_ALPHA,
    AXIS,
    CATEGORICAL,
    CRITICAL,
    DIVERGING_MID,
    DIVERGING_NEG,
    DIVERGING_POS,
    DIVERGING_SCALE,
    FONT_FAMILY,
    GOOD,
    GRID,
    INK,
    INK_SECONDARY,
    OTHER,
    PAGE,
    SCATTER_SLOTS,
    SEQUENTIAL,
    SERIOUS,
    SURFACE,
    WARNING,
    rgba,
    slot,
)

__all__ = ["AREA_ALPHA", "AXIS", "CATEGORICAL", "CRITICAL", "DIVERGING_MID", "DIVERGING_NEG",
           "DIVERGING_POS", "DIVERGING_SCALE", "FONT_FAMILY", "GOOD", "GRID", "INK",
           "INK_SECONDARY", "OTHER", "PAGE", "SCATTER_SLOTS", "SEQUENTIAL", "SERIOUS", "SURFACE",
           "WARNING", "rgba", "slot"]  # fmt: skip
