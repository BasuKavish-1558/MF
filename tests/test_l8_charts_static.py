"""L8 static charts: kaleido PNGs at the asked size, and every fallback returns None (the export
then writes tables only) with the exception type logged, never figure data. The kaleido server
the session's other tests use is never stopped here (stop / start are replaced by fakes)."""

from __future__ import annotations

import logging
import struct
import sys

import plotly.graph_objects as go
import pytest

import export.charts_static as cs
from viz.charts import no_data

PNG = b"\x89PNG\r\n\x1a\n"


def _size(png: bytes) -> tuple[int, int]:
    return struct.unpack(">II", png[16:24])  # IHDR width, height


def _fig() -> go.Figure:
    return go.Figure(go.Bar(x=["Fund A", "Fund B"], y=[1200.0, -300.0]))


def test_renders_a_png_at_the_requested_size() -> None:
    png = cs.fig_to_png(_fig(), 300, 200, scale=2)
    assert png is not None and png[:8] == PNG
    assert _size(png) == (600, 400)


def test_height_comes_from_the_figure_then_the_default() -> None:
    fig = _fig()
    fig.update_layout(height=150)
    assert _size(cs.fig_to_png(fig, 200)) == (200, 150)
    assert _size(cs.fig_to_png(_fig(), 200)) == (200, cs.DEFAULT_HEIGHT)


def test_no_figure_and_no_data_give_none() -> None:
    assert cs.fig_to_png(None) is None
    assert cs.fig_to_png(no_data("Top and bottom")) is None


def test_a_render_failure_gives_none_and_logs_the_type_only(monkeypatch, caplog) -> None:
    import plotly.io as pio

    def boom(*a, **k):
        raise ValueError("FAKE-FOLIO-998877 in the figure")

    monkeypatch.setattr(pio, "to_image", boom)
    with caplog.at_level(logging.DEBUG):
        assert cs.fig_to_png(_fig()) is None
    assert "ValueError" in caplog.text and "998877" not in caplog.text


def test_a_non_png_result_gives_none(monkeypatch) -> None:
    import plotly.io as pio

    monkeypatch.setattr(pio, "to_image", lambda *a, **k: b"<svg/>")
    assert cs.fig_to_png(_fig()) is None


def test_a_server_that_cannot_start_falls_back(monkeypatch, caplog) -> None:
    import kaleido

    def no_browser(*a, **k):
        raise RuntimeError("FAKE-PATH C:/Users/someone/chrome")

    monkeypatch.setitem(cs._STATE, "server", None)
    monkeypatch.setattr(kaleido, "start_sync_server", no_browser)
    with caplog.at_level(logging.DEBUG):
        cs._ensure_server()
    assert cs._STATE["server"] is False
    assert "RuntimeError" in caplog.text and "someone" not in caplog.text
    cs._ensure_server()  # decided once: no second attempt
    assert cs._STATE["server"] is False


def test_the_server_starts_once_and_stops_at_exit(monkeypatch) -> None:
    import atexit

    import kaleido

    started, registered = [], []
    monkeypatch.setitem(cs._STATE, "server", None)
    monkeypatch.setattr(kaleido, "start_sync_server", lambda **k: started.append(k))
    monkeypatch.setattr(atexit, "register", registered.append)
    cs._ensure_server()
    cs._ensure_server()
    assert started == [{"silence_warnings": True}] and registered == [cs._stop_server]
    assert cs._STATE["server"] is True


def test_stopping_never_raises(monkeypatch, caplog) -> None:
    import kaleido

    stopped = []
    monkeypatch.setattr(kaleido, "stop_sync_server", lambda **k: stopped.append(k))
    cs._stop_server()
    assert stopped == [{"silence_warnings": True}]

    def fail(**k):
        raise OSError("FAKE-SECRET-OTP 4321")

    monkeypatch.setattr(kaleido, "stop_sync_server", fail)
    with caplog.at_level(logging.DEBUG, logger=cs._log.name):  # the logger's own level is INFO
        cs._stop_server()
    assert "OSError" in caplog.text and "4321" not in caplog.text


def test_status_without_kaleido(monkeypatch) -> None:
    monkeypatch.setitem(cs._STATE, "status", None)
    monkeypatch.setitem(sys.modules, "kaleido", None)  # import kaleido -> ImportError
    assert cs.renderer_status() == (False, "kaleido unavailable")
    cs.reset_status()
    assert cs._STATE["status"] is None


def test_status_when_a_test_render_fails(monkeypatch) -> None:
    monkeypatch.setitem(cs._STATE, "status", None)
    monkeypatch.setattr(cs, "fig_to_png", lambda *a, **k: None)
    assert cs.renderer_status() == (False, "kaleido unavailable")


def test_status_is_cached(monkeypatch) -> None:
    monkeypatch.setitem(cs._STATE, "status", None)
    calls = []

    def fake(*a, **k):
        calls.append(1)
        return PNG + b"rest"

    monkeypatch.setattr(cs, "fig_to_png", fake)
    assert cs.renderer_status() == (True, "kaleido")
    assert cs.renderer_status() == (True, "kaleido") and calls == [1]


@pytest.mark.parametrize("bad", [0, -5])
def test_a_zero_or_negative_width_falls_back_without_raising(bad) -> None:
    out = cs.fig_to_png(_fig(), bad, 120)
    assert out is None or out[:8] == PNG
