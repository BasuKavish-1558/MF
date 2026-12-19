"""The one palette module (L7, moved to ``viz`` in L8): every colour the charts and the exports
use lives here.

Values are the validated reference instance of the dataviz skill (light mode): categorical
hues in a fixed order (never cycled; past the slot cap a series folds into "Other"), one
sequential hue (blue), a blue <-> red diverging pair with a grey midpoint, and recessive
chrome. No other module may hard-code a hex colour (guarded in ``tests/test_l7_charts.py``
and ``tests/test_l8_security.py``). ``app/components/palette.py`` re-exports this module.
"""

from __future__ import annotations

# Categorical slots, fixed order. Adjacent pairs pass the CVD checks; scatter / bubble charts
# (all pairs on screen together) may use only the first three, then "Other".
CATEGORICAL: tuple[str, ...] = (
    "#257de0",  # 1 blue
    "#f47230",  # 2 orange
    "#00b894",  # 3 aqua
    "#f2a600",  # 4 yellow
    "#ee7fac",  # 5 magenta
    "#008a17",  # 6 green
    "#6a4ce2",  # 7 violet
    "#ec4647",  # 8 red
)
SCATTER_SLOTS = 3
OTHER = "#a3a3a3"  # neutral grey for the folded "Other" series

# Sequential (magnitude): one hue, light -> dark.
SEQUENTIAL: tuple[str, ...] = ("#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd",
                               "#1757ac", "#0e3d7e")  # fmt: skip

# Diverging (polarity): red (negative) <- grey midpoint -> blue (positive).
DIVERGING_NEG = "#dc3c3d"
DIVERGING_MID = "#efefef"
DIVERGING_POS = "#1b64be"
DIVERGING_SCALE: list[list] = [[0.0, DIVERGING_NEG], [0.5, DIVERGING_MID], [1.0, DIVERGING_POS]]

# Status (reserved: only when the colour means good / warning / serious / critical).
GOOD = "#0aac23"
WARNING = "#fbb315"
SERIOUS = "#f18a59"
CRITICAL = "#dc3c3d"

# Chrome and ink.
SURFACE = "#ffffff"
PAGE = "#f9f9f9"
INK = "#191919"
INK_SECONDARY = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"
AREA_ALPHA = 0.10  # area fills are a wash of the series hue

FONT_FAMILY = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def slot(i: int) -> str:
    """Categorical slot ``i`` (0-based); past the eighth slot -> the "Other" grey."""
    return CATEGORICAL[i] if 0 <= i < len(CATEGORICAL) else OTHER


def rgba(hex_colour: str, alpha: float) -> str:
    """``#rrggbb`` -> ``rgba(r,g,b,alpha)`` (for area washes)."""
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"
