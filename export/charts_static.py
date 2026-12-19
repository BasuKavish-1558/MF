"""Static chart images for the exports (L8): a plotly figure -> PNG bytes through kaleido.

:func:`fig_to_png` never raises: on any failure (kaleido or Chrome missing, a render error) it
returns None and logs the reason as an exception type only, never figure data. Callers then
write tables only and say so ("charts not rendered: kaleido unavailable"). One kaleido server
is started per process on first use (renders after the first take ~0.15 s) and stopped at
exit; renders are serialised by a lock (Streamlit runs download callables on other threads).
"""

from __future__ import annotations

import atexit
import threading
import warnings
from typing import Any

from core.utils import get_logger
from viz.charts import is_no_data

_log = get_logger("export.charts")
_LOCK = threading.Lock()
_STATE: dict[str, Any] = {"server": None, "status": None}
DEFAULT_WIDTH = 1000
DEFAULT_HEIGHT = 420


def _stop_server() -> None:
    try:
        import kaleido

        kaleido.stop_sync_server(silence_warnings=True)
    except Exception as exc:  # noqa: BLE001 - best effort at exit
        _log.debug("kaleido server stop failed (%s)", type(exc).__name__)


def _ensure_server() -> None:
    """Start kaleido's sync server once (falls back to one browser per render if it fails)."""
    if _STATE["server"] is not None:
        return
    try:
        import kaleido

        kaleido.start_sync_server(silence_warnings=True)
        atexit.register(_stop_server)
        _STATE["server"] = True
    except Exception as exc:  # noqa: BLE001 - kaleido missing or no browser
        _STATE["server"] = False
        _log.info("kaleido server not started (%s)", type(exc).__name__)


def fig_to_png(fig: Any, width: int | None = None, height: int | None = None,
               scale: float = 1.0) -> bytes | None:  # fmt: skip
    """PNG bytes of ``fig`` at ``width`` x ``height`` CSS pixels times ``scale``, or None."""
    if fig is None or is_no_data(fig):
        return None
    w = int(width or DEFAULT_WIDTH)
    h = int(height or getattr(fig.layout, "height", None) or DEFAULT_HEIGHT)
    try:
        import plotly.io as pio

        with _LOCK:
            _ensure_server()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # kaleido's server / option notices
                data = pio.to_image(fig, format="png", width=w, height=h, scale=float(scale))
    except Exception as exc:  # noqa: BLE001 - never fail an export over a picture
        _log.warning("chart not rendered (%s)", type(exc).__name__)
        return None
    return data if isinstance(data, bytes) and data[:8] == b"\x89PNG\r\n\x1a\n" else None


def renderer_status() -> tuple[bool, str]:
    """(True, "kaleido") if a tiny test figure renders, else (False, the reason). Cached."""
    if _STATE["status"] is None:
        try:
            import kaleido  # noqa: F401 - availability check
            import plotly.graph_objects as go
        except ImportError:
            _STATE["status"] = (False, "kaleido unavailable")
        else:
            png = fig_to_png(go.Figure(go.Bar(x=["a"], y=[1])), 60, 40)
            _STATE["status"] = (True, "kaleido") if png else (False, "kaleido unavailable")
    return _STATE["status"]


def reset_status() -> None:
    """Forget the cached renderer status (tests)."""
    _STATE["status"] = None
