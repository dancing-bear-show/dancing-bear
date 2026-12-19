"""Refresh/polling mixin extracted from _menubar_app.py."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from telemetry._menubar_app_state import (
    _WINDOWS,
    MenuRefreshData,
    _month_since,
    _window_since,
)
from telemetry._menubar_budget import _safe_float
from telemetry._menubar_config import (
    _DEFAULT_ICON_TEMPLATE,
    _DEFAULT_POLL_INTERVAL,
    _any_otel_sections_enabled,
    _icon_template_vars,
    _load_config,
)
from telemetry.ccpulse_reader import read_current as _read_ccpulse
from telemetry.models import SessionSummary


class RefreshMixin:  # pragma: no cover  # fmt: skip
    """Poll timer, data loading, and the periodic refresh cycle."""

    # Provided by the host app (_menubar_app.py); Any because rumps is darwin-only.
    _transcript: Any
    _otel: Any
    _window_idx: int
    _otel_data_available: bool
    _otel_cost_1d: float
    _last_cfg: dict
    _poll_timer: Any
    _refresh_running: bool
    _refresh_count: int
    _cached_avg_hourly: float
    _cached_mtd_cost: float
    _info_refresh_stat: Any
    title: str

    if TYPE_CHECKING:
        # Provided by MenuMixin; declared under TYPE_CHECKING so they do not
        # shadow the real methods in the MRO.
        def _update_menu(
            self,
            data: MenuRefreshData,
            recent: list[SessionSummary],
            cfg: dict,
            insights: dict | None = None,
            icon_window_totals: dict | None = None,
        ) -> None:
            """Defined by MenuMixin."""

        def _rebuild_menu(self, cfg: dict) -> None:
            """Defined by MenuMixin."""

    def _refresh_once(self, sender: Any) -> None:
        sender.stop()
        self._refresh(sender)

    def _restart_poll_timer_if_changed(self, cfg: dict) -> None:
        """Restart the poll timer if cfg's poll_interval differs from the last-seen config."""
        new_interval = int(cfg.get("poll_interval", _DEFAULT_POLL_INTERVAL))
        old_interval = int(self._last_cfg.get("poll_interval", _DEFAULT_POLL_INTERVAL))
        if new_interval == old_interval or self._poll_timer is None:
            return
        import rumps as _rumps

        self._poll_timer.stop()
        self._poll_timer = _rumps.Timer(self._refresh, new_interval)
        self._poll_timer.start()

    def _refresh(self, _sender: object) -> None:  # noqa: ARG002
        if self._refresh_running:
            return
        self._refresh_running = True
        t0 = time.monotonic()
        try:
            cfg = _load_config()
            cfg_changed = cfg != self._last_cfg
            if cfg_changed:
                self._restart_poll_timer_if_changed(cfg)
                self._last_cfg = cfg
            s = cfg["sections"]
            window_totals = self._load_window_totals()
            self._refresh_count += 1
            if self._refresh_count == 1 or self._refresh_count % 10 == 0:
                self._cached_avg_hourly = self._load_avg_hourly()
                self._cached_mtd_cost = self._load_mtd_cost()
            avg_hourly = self._cached_avg_hourly
            mtd_cost = self._cached_mtd_cost
            recent = self._load_recent() if s["active_sessions"]["enabled"] else []
            insights = self._load_insights() if s["insights"]["enabled"] else None
            icon_template = str(cfg.get("icon_display") or _DEFAULT_ICON_TEMPLATE)
            icon_ctx = self._fetch_icon_window_totals(icon_template, window_totals, cfg)
            prev_otel_available = self._otel_data_available
            self._update_menu(
                MenuRefreshData(window_totals, avg_hourly, mtd_cost),
                recent,
                cfg,
                insights,
                icon_window_totals=icon_ctx,
            )
            if cfg_changed or self._otel_data_available != prev_otel_available:
                self._rebuild_menu(cfg)
            elapsed = time.monotonic() - t0
            self._info_refresh_stat.title = f"  Refresh: {elapsed:.1f}s"
        except Exception:  # nosec B110 - menubar refresh errors are non-fatal; app continues running
            self.title = "?"
        finally:
            self._refresh_running = False

    def _refresh_otel_icon_cost(self) -> None:
        try:
            od = self._otel.get_display_data(window="24h")
            if od.available and od.otel_usage is not None:
                self._otel_cost_1d = od.otel_usage.cost_24h
            else:
                self._otel_cost_1d = 0.0
        except Exception:  # nosec B110 - OTel unavailability is expected; icon falls back to 0.0
            self._otel_cost_1d = 0.0

    def _fetch_icon_window_totals(
        self, template: str, window_totals: dict, cfg: dict | None = None
    ) -> dict[str, dict]:
        refs = _icon_template_vars(template)
        out: dict[str, dict] = {}
        _, current_secs = _WINDOWS[self._window_idx]
        if "1h_spend" in refs or "tokens_1h" in refs:
            out["1h"] = (
                window_totals if current_secs == 3600 else self._load_window_totals_for(3600)
            )
        if "1d_spend" in refs:
            out["1d"] = (
                window_totals if current_secs is None else self._load_window_totals_for(None)
            )
        if "otel_1d" in refs and not _any_otel_sections_enabled(cfg or {}):
            self._refresh_otel_icon_cost()
        return out

    def _load_insights(self) -> dict | None:
        try:
            return _read_ccpulse()
        except Exception:  # nosec B110 - ccpulse unavailability is expected; insights section shows placeholder
            return None

    def _load_window_totals(self) -> dict:
        try:
            _, secs = _WINDOWS[self._window_idx]
            return self._transcript.get_windowed_totals(since=_window_since(secs))
        except Exception:  # nosec B110 - transcript read failures are non-fatal; show zeroes
            return {
                "cost": 0.0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "sessions": 0,
                "cost_is_estimated": False,
                "models": {},
                "hourly_costs": [0.0] * 12,
            }

    def _load_avg_hourly(self) -> float:
        try:
            totals = self._transcript.get_windowed_totals(since=_window_since(30 * 86400))
            return _safe_float(totals["cost"], 0.0) / (30 * 24)
        except Exception:  # nosec B110 - transcript read failure falls back to 0.0
            return 0.0

    def _load_mtd_cost(self) -> float:
        try:
            totals = self._transcript.get_windowed_totals(since=_month_since())
            return _safe_float(totals["cost"], 0.0)
        except Exception:  # nosec B110 - transcript read failure falls back to 0.0
            return 0.0

    def _load_recent(self) -> list[SessionSummary]:
        try:
            _, secs = _WINDOWS[self._window_idx]
            since = _window_since(secs)
            return self._transcript.get_sessions(since=since)
        except Exception:  # nosec B110 - transcript read failure returns empty list
            return []

    def _load_window_totals_for(self, secs: int | None) -> dict:
        try:
            return self._transcript.get_windowed_totals(since=_window_since(secs))
        except Exception:  # nosec B110 - transcript read failure returns empty dict
            return {"cost": 0.0, "input_tokens": 0, "output_tokens": 0}
