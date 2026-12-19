"""TelemetryMenubarApp: the macOS menubar app (rumps) and its widget wiring."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rumps import App as _AppBase

try:
    import rumps

    _HAS_RUMPS = True
    if not TYPE_CHECKING:
        _AppBase = rumps.App
except ImportError:
    _HAS_RUMPS = False
    rumps = None
    if not TYPE_CHECKING:
        _AppBase = object

from telemetry._menubar_app_actions import ActionsMixin
from telemetry._menubar_app_menu import MenuMixin
from telemetry._menubar_app_refresh import RefreshMixin
from telemetry._menubar_app_state import _get_app_version
from telemetry._menubar_config import (
    _DEFAULT_POLL_INTERVAL,
    _INSIGHTS_TIP_ROWS,
    _load_config,
)
from telemetry.otel.menubar_provider import OtelMenubarProvider
from telemetry.providers.transcript import TranscriptProvider


class TelemetryMenubarApp(MenuMixin, RefreshMixin, ActionsMixin, _AppBase):  # pragma: no cover  # fmt: skip
    menu: Any  # rumps.App.menu property — unannotated in rumps source; declared here to silence has-type
    _DETAIL_SESSIONS = 2

    def __init__(self) -> None:
        if not _HAS_RUMPS:
            raise RuntimeError(
                "ClaudeStats requires rumps — macOS only. Install with: pip install rumps"
            )
        import telemetry.menubar as _menubar_shim

        _menubar_shim._acquire_instance_lock()
        super().__init__(name="ClaudeStats", title="...", icon=None, quit_button=None)

        self._transcript = TranscriptProvider()
        self._otel = OtelMenubarProvider()
        self._window_idx = 0
        self._otel_window_idx: int = 0
        self._otel_data_available: bool = False
        self._otel_cost_1d: float = 0.0
        self._last_cfg: dict = {}
        self._poll_timer: rumps.Timer | None = None
        self._refresh_running: bool = False
        self._refresh_count: int = 0
        self._cached_avg_hourly: float = 0.0
        self._cached_mtd_cost: float = 0.0

        self._hdr_usage = rumps.MenuItem("-- Usage --", callback=self._on_cycle_window)
        self._info_usage_cost = rumps.MenuItem("  Cost: ...")
        self._info_usage_cost.set_callback(None)
        self._info_usage_tokens = rumps.MenuItem("  Tokens: ...")
        self._info_usage_tokens.set_callback(None)
        self._info_usage_sessions = rumps.MenuItem("  Sessions: ...")
        self._info_usage_sessions.set_callback(None)
        self._info_usage_rate = rumps.MenuItem("  Rate: ...")
        self._info_usage_rate.set_callback(None)
        self._info_usage_sparkline = rumps.MenuItem("  ...")
        self._info_usage_sparkline.set_callback(None)

        self._hdr_models = rumps.MenuItem("-- Models --")
        self._hdr_models.set_callback(None)
        self._model_rows: list[rumps.MenuItem] = []
        for _ in range(4):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._model_rows.append(item)

        self._hdr_sessions = rumps.MenuItem("-- Active Sessions (last 1h) --")
        self._hdr_sessions.set_callback(None)
        self._session_rows: list[rumps.MenuItem] = []
        for _ in range(self._DETAIL_SESSIONS):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._session_rows.append(item)
        self._session_more = rumps.MenuItem("  -")
        self._session_more.set_callback(None)

        self._hdr_insights = rumps.MenuItem("-- Insights --")
        self._hdr_insights.set_callback(None)
        self._info_insights_summary = rumps.MenuItem("  -")
        self._info_insights_summary.set_callback(None)
        self._insights_tip_rows: list[rumps.MenuItem] = []
        self._insights_tip_hints: list[dict] = [{} for _ in range(_INSIGHTS_TIP_ROWS)]
        for i in range(_INSIGHTS_TIP_ROWS):
            item = rumps.MenuItem(
                f"  insights_tip_{i + 1}",
                callback=self._make_tip_click_handler(i),
            )
            self._insights_tip_rows.append(item)

        self._hdr_otel_usage = rumps.MenuItem("", callback=self._on_cycle_otel_window)
        self._otel_usage_rows: list[rumps.MenuItem] = []
        for _ in range(4):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._otel_usage_rows.append(item)

        self._hdr_otel_models = rumps.MenuItem("")
        self._hdr_otel_models.set_callback(None)
        self._otel_model_rows: list[rumps.MenuItem] = []
        for _ in range(4):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._otel_model_rows.append(item)

        self._hdr_otel_meta = rumps.MenuItem("")
        self._hdr_otel_meta.set_callback(None)
        self._otel_meta_rows: list[rumps.MenuItem] = []
        for _ in range(4):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._otel_meta_rows.append(item)

        self._hdr_hooks = rumps.MenuItem("")
        self._hdr_hooks.set_callback(None)
        self._hook_rows: list[rumps.MenuItem] = []
        for _ in range(4):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._hook_rows.append(item)

        self._hdr_tools = rumps.MenuItem("")
        self._hdr_tools.set_callback(None)
        self._tool_rows: list[rumps.MenuItem] = []
        for _ in range(5):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._tool_rows.append(item)

        self._hdr_code = rumps.MenuItem("")
        self._hdr_code.set_callback(None)
        self._code_rows: list[rumps.MenuItem] = []
        for _ in range(5):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._code_rows.append(item)

        self._hdr_skills = rumps.MenuItem("")
        self._hdr_skills.set_callback(None)
        self._skill_rows: list[rumps.MenuItem] = []
        for _ in range(2):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._skill_rows.append(item)

        self._hdr_session_patterns = rumps.MenuItem("")
        self._hdr_session_patterns.set_callback(None)
        self._session_pattern_rows: list[rumps.MenuItem] = []
        for _ in range(3):
            item = rumps.MenuItem("  -")
            item.set_callback(None)
            self._session_pattern_rows.append(item)

        self._info_refresh_stat = rumps.MenuItem("  Refresh: —")
        self._info_refresh_stat.set_callback(None)
        self._info_version = rumps.MenuItem(f"  {_get_app_version()}")
        self._info_version.set_callback(None)
        self._btn_configure = rumps.MenuItem("  Configure…", callback=self._on_configure)
        self._btn_clear = rumps.MenuItem(
            "  Clear sessions older than 30d...", callback=self._on_clear
        )
        self._btn_login_item = rumps.MenuItem(
            "  Start at login", callback=self._on_toggle_login_item
        )
        self._btn_quit = rumps.MenuItem("Quit", callback=rumps.quit_application)

        initial_cfg = _load_config()
        self._rebuild_menu(initial_cfg)

        poll_secs = int(initial_cfg.get("poll_interval", _DEFAULT_POLL_INTERVAL))
        self._poll_timer = rumps.Timer(self._refresh, poll_secs)
        self._poll_timer.start()
        rumps.Timer(self._refresh_once, 0.5).start()
