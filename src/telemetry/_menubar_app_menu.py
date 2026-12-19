"""Menu build/update mixin extracted from _menubar_app.py."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from core.date_utils import now_utc
from core.format_utils import format_tokens as _format_tokens
from telemetry._menubar_app_insights import InsightsMixin
from telemetry._menubar_app_otel import OtelSectionsMixin
from telemetry._menubar_app_state import (
    _OTEL_WINDOWS,
    _WINDOWS,
    MenuRefreshData,
    _project_short,
    _window_since,
)
from telemetry._menubar_budget import _budget_score
from telemetry._menubar_config import (
    _DEFAULT_ICON_TEMPLATE,
    _DEFAULT_MONTHLY_BUDGET,
    _OTEL_SECTION_KEYS,
)
from telemetry._menubar_display import _age_str, _model_short, _rate_str, _sparkline
from telemetry._menubar_renderers import _render_icon_plain
from telemetry.models import SessionSummary
from telemetry.otel.menubar_provider import OtelDisplayData
from telemetry.tui import format_cost as _format_cost


class MenuMixin(OtelSectionsMixin, InsightsMixin):  # pragma: no cover  # fmt: skip
    """Menu assembly, per-section updates, and the status-bar icon."""

    # Provided by the host app (_menubar_app.py); Any because rumps is darwin-only.
    menu: Any
    title: str
    _nsapp: Any
    _DETAIL_SESSIONS: int
    _otel: Any
    _window_idx: int
    _otel_window_idx: int
    _otel_data_available: bool
    _otel_cost_1d: float
    _hdr_usage: Any
    _hdr_models: Any
    _hdr_sessions: Any
    _hdr_insights: Any
    _info_usage_cost: Any
    _info_usage_tokens: Any
    _info_usage_sessions: Any
    _info_usage_rate: Any
    _info_usage_sparkline: Any
    _info_insights_summary: Any
    _info_refresh_stat: Any
    _info_version: Any
    _model_rows: list[Any]
    _session_rows: list[Any]
    _session_more: Any
    _insights_tip_rows: list[Any]
    _btn_configure: Any
    _btn_clear: Any
    _btn_login_item: Any
    _btn_quit: Any

    if TYPE_CHECKING:
        # Provided by RefreshMixin; declared under TYPE_CHECKING so it does not
        # shadow the real method in the MRO.
        def _refresh(self, _sender: object) -> None:
            """Defined by RefreshMixin."""

    def _otel_section_specs(self) -> list[tuple[str, object, list]]:
        """Return (config_key, header_item, row_items) for each OTel menu section."""
        return [
            ("otel_usage", self._hdr_otel_usage, self._otel_usage_rows),
            ("otel_models", self._hdr_otel_models, self._otel_model_rows),
            ("otel_meta", self._hdr_otel_meta, self._otel_meta_rows),
            ("otel_hooks", self._hdr_hooks, self._hook_rows),
            ("otel_tools", self._hdr_tools, self._tool_rows),
            ("otel_code", self._hdr_code, self._code_rows),
            ("otel_skills", self._hdr_skills, self._skill_rows),
            ("otel_sessions", self._hdr_session_patterns, self._session_pattern_rows),
        ]

    def _append_otel_items(self, items: list, s: dict) -> None:
        """Append enabled OTel section headers/rows to items, with a separator if needed."""
        if not self._otel_data_available:
            return
        for key, hdr, rows in self._otel_section_specs():
            if s.get(key, {}).get("enabled", False):
                prefix = [None] if items else []
                items += [*prefix, hdr, *rows]

    def _append_usage_items(self, items: list, u: dict) -> None:
        """Append the usage section (cost + optional detail rows) to items."""
        if not u["enabled"]:
            return
        prefix = [None] if items else []
        items += [*prefix, self._hdr_usage, self._info_usage_cost]
        optional_rows = [
            (u["show_tokens"], self._info_usage_tokens),
            (u["show_sessions"], self._info_usage_sessions),
            (u["show_rate"], self._info_usage_rate),
            (u["show_sparkline"], self._info_usage_sparkline),
        ]
        items += [row for enabled, row in optional_rows if enabled]

    def _rebuild_menu(self, cfg: dict) -> None:  # NOSONAR - menu section assembly; sequential structure is inherent  # fmt: skip
        s = cfg["sections"]
        items: list = []
        self._append_otel_items(items, s)
        self._append_usage_items(items, s["usage"])
        if s["models"]["enabled"]:
            items += [None, self._hdr_models, *self._model_rows]
        if s["active_sessions"]["enabled"]:
            items += [None, self._hdr_sessions, *self._session_rows, self._session_more]
        if s["insights"]["enabled"]:
            items += [
                None,
                self._hdr_insights,
                self._info_insights_summary,
                *self._insights_tip_rows,
            ]
        items += [
            None,
            self._info_refresh_stat,
            self._info_version,
            self._btn_configure,
            self._btn_clear,
            self._btn_login_item,
            None,
            self._btn_quit,
        ]
        self.menu.clear()
        self.menu = items
        from telemetry import login_item as _li

        self._btn_login_item.state = 1 if _li.is_enabled() else 0

    def _on_cycle_window(self, _sender: object) -> None:  # noqa: ARG002
        self._window_idx = (self._window_idx + 1) % len(_WINDOWS)
        self._refresh(None)

    def _on_cycle_otel_window(self, _sender: object) -> None:  # noqa: ARG002
        self._otel_window_idx = (self._otel_window_idx + 1) % len(_OTEL_WINDOWS)
        self._refresh(None)

    def _set_icon(
        self, template: str, icon_ctx: dict[str, dict], mtd_cost: float, budget: float
    ) -> None:
        score = _budget_score(mtd_cost, budget)
        otel_cost_1d = self._otel_cost_1d
        # Late import from menubar shim so tests can patch menubar._HAS_APPKIT and
        # menubar.NSColor / NSFont etc. via patch.multiple(menubar_module, ...).
        import telemetry.menubar as _mb

        if _mb._HAS_APPKIT:
            try:
                attr = _mb._compose_icon_attributed(
                    template, icon_ctx, mtd_cost, score, otel_cost_1d
                )
                self._nsapp.nsstatusitem.setAttributedTitle_(attr)
                return
            except Exception:  # nosec B110 - AppKit error falls back to plain text icon
                pass
        self.title = _render_icon_plain(template, icon_ctx, mtd_cost, score, otel_cost_1d)

    def _update_menu(
        self,
        data: MenuRefreshData,
        recent: list[SessionSummary],
        cfg: dict,
        insights: dict | None = None,
        icon_window_totals: dict | None = None,
    ) -> None:
        budget = float(cfg.get("monthly_budget") or _DEFAULT_MONTHLY_BUDGET)
        icon_template = str(cfg.get("icon_display") or _DEFAULT_ICON_TEMPLATE)
        label, secs = _WINDOWS[self._window_idx]
        next_label, _ = _WINDOWS[(self._window_idx + 1) % len(_WINDOWS)]
        self._hdr_usage.title = f"-- Usage ({label}) [click: {next_label}] --"
        window_totals = data.window_totals
        total_cost = window_totals["cost"]
        total_in = window_totals["input_tokens"]
        total_out = window_totals["output_tokens"]
        any_estimated = window_totals["cost_is_estimated"]
        window_secs = (
            secs if secs is not None else int((now_utc() - _window_since(None)).total_seconds())
        )
        self._info_usage_cost.title = f"  Cost: {_format_cost(total_cost, any_estimated)}"
        self._info_usage_tokens.title = (
            f"  Tokens: {_format_tokens(total_in)} in / {_format_tokens(total_out)} out"
        )
        self._info_usage_sessions.title = f"  Sessions: {window_totals['sessions']}"
        self._info_usage_rate.title = _rate_str(total_cost, window_secs, data.avg_hourly)
        self._info_usage_sparkline.title = _sparkline(window_totals.get("hourly_costs", []))
        self._set_icon(icon_template, icon_window_totals or {}, data.mtd_cost, budget)
        self._update_conditional_sections(window_totals, recent, cfg, insights, label)

    def _apply_otel_data(self, otel_data: OtelDisplayData | None, s: dict) -> None:
        """Update OTel sections and cached 1d cost from a fetched OtelDisplayData (or None)."""
        if otel_data is None:
            self._otel_data_available = False
            return
        self._update_otel_sections(otel_data, s)
        self._otel_data_available = otel_data.available
        if otel_data.available and otel_data.otel_usage is not None:
            self._otel_cost_1d = otel_data.otel_usage.cost_24h
        else:
            self._otel_cost_1d = 0.0

    def _update_conditional_sections(
        self,
        window_totals: dict,
        recent: list[SessionSummary],
        cfg: dict,
        insights: dict | None,
        label: str,
    ) -> None:
        s = cfg["sections"]
        if s["models"]["enabled"]:
            self._hdr_models.title = f"-- Models ({label}) --"
            self._update_model_rows(window_totals.get("models", {}))
        if s["active_sessions"]["enabled"]:
            self._update_session_rows(recent, label)
        if s["insights"]["enabled"]:
            self._render_insights(insights, max_tips=s["insights"]["max_tips"])

        _any_otel_enabled = any(s.get(k, {}).get("enabled", False) for k in _OTEL_SECTION_KEYS)
        _, otel_window = _OTEL_WINDOWS[self._otel_window_idx]
        otel_data = self._otel.get_display_data(window=otel_window) if _any_otel_enabled else None

        self._apply_otel_data(otel_data, s)

    def _update_model_rows(self, models: dict[str, float]) -> None:
        ranked = sorted(models.items(), key=lambda kv: kv[1], reverse=True)
        for idx, row in enumerate(self._model_rows):
            if idx < len(ranked):
                name, cost = ranked[idx]
                row.title = f"  {_model_short(name):<18}  {_format_cost(cost)}"
            else:
                row.title = "  -" if ranked else "  (none)"

    @staticmethod
    def _format_session_row_title(s: SessionSummary, now_ts: float) -> str:
        """Build the menu row title for one active-session summary."""
        age_ref = s.end_time or s.start_time
        age_secs = now_ts - age_ref.timestamp()
        return (
            f"  {_project_short(s)}"
            f"  {_format_cost(s.total_cost, s.cost_is_estimated)}"
            f"  {_format_tokens(s.input_tokens)}in/{_format_tokens(s.output_tokens)}out"
            f"  {_age_str(age_secs)}"
        )

    def _session_more_title(self, recent: list[SessionSummary], label: str) -> str:
        """Build the '...and N more' summary title, or a fallback when empty."""
        rest = recent[self._DETAIL_SESSIONS :]
        if rest:
            return f"  ...and {len(rest)} more  {_format_cost(sum(s.total_cost for s in rest))}"
        if recent:
            return "  -"
        return f"  no sessions in {label}"

    def _update_session_rows(self, recent: list[SessionSummary], label: str) -> None:
        self._hdr_sessions.title = f"-- Active Sessions ({label}) --"
        now_ts = time.time()
        for idx, row in enumerate(self._session_rows):
            row.title = (
                self._format_session_row_title(recent[idx], now_ts) if idx < len(recent) else "  -"
            )
        self._session_more.title = self._session_more_title(recent, label)
