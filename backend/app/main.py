"""
TradeLens AI - Hardened Home Mac Backend REST API Service
Serves private-network-gated endpoints for live shortlisting, deep-dive stock analysis,
position monitoring, explicit broker session unlock, and 7-signal runtime safety telemetry.
"""

from __future__ import annotations

import hmac
import inspect
import json
import logging
import os
import stat
import sys
import threading
import time
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]


def read_env_dict(
    base_env: Optional[Dict[str, str]] = None,
    overwrite: bool = False,
    env_path: Optional[Path | str] = None,
    require_strict_perms: bool = False,
) -> Dict[str, str]:
    """
    Read runtime environment variables strictly from the repository root `.env`
    (or an explicit `env_path` / `TRADELENS_ENV_FILE`). Never walks parent directories
    above `REPO_ROOT`.
    """
    merged = dict(base_env if base_env is not None else os.environ)
    if env_path is not None:
        target_env: Optional[Path] = Path(env_path)
    elif "TRADELENS_ENV_FILE" in merged:
        raw_env_file = str(merged.get("TRADELENS_ENV_FILE", "")).strip()
        target_env = Path(raw_env_file) if raw_env_file else None
    else:
        target_env = REPO_ROOT / ".env"

    if target_env is not None and (target_env.exists() or target_env.is_symlink()):
        if require_strict_perms:
            if target_env.is_symlink():
                raise PermissionError(
                    f"Refusing to load symlinked '{target_env}' in hardened remote mode."
                )
            mode = stat.S_IMODE(target_env.stat().st_mode)
            if (mode & 0o077) != 0:
                raise PermissionError(
                    f"Refusing to load '{target_env}' with permissive mode {oct(mode)}; "
                    "restrict permissions with chmod 600 .env first."
                )
        elif target_env.is_symlink():
            raise PermissionError(f"Refusing to load symlinked '{target_env}'.")
        if target_env.exists():
            for key, val in parse_dotenv_content(
                target_env.read_text(encoding="utf-8"),
                strict_syntax=True,
            ).items():
                if overwrite or key not in merged:
                    merged[key] = val
    return merged


def load_env(
    overwrite: bool = False,
    env_path: Optional[Path | str] = None,
    require_strict_perms: bool = False,
) -> None:
    for key, val in read_env_dict(
        overwrite=overwrite,
        env_path=env_path,
        require_strict_perms=require_strict_perms,
    ).items():
        if overwrite or key not in os.environ:
            os.environ[key] = val


# Ensure core packages can be imported regardless of working directory invocation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.ledger import ledger_manager
from app.core.options_analytics import get_strike_step
from app.core.shortlist_engine import (
    evaluate_single_stock_full_profile,
    monitor_open_positions,
    scan_and_shortlist_universe,
)
from app.core.tip_verifier import verify_tip_setup
from app.data.angel_one import AngelOneSmartAPIProvider, TOKEN_TO_SYMBOL
from app.data.base import DataStatus
from app.data.angel_one_ws import AngelOneSmartWebSocketFeed, MODE_QUOTE
from app.data.chart_ohlcv_service import ChartOHLCVService, SUPPORTED_CHART_TIMEFRAMES
from app.data.fno_tokens import FNO_TOKEN_MAP
from app.data.session_clock import IndianMarketSessionClock
from app.data.sample_universe import SampleUniverseProvider
from backend.app.runtime.health_and_safety import (
    BrokerAuthState,
    FeedState,
    MarketDataDeliveryState,
    NetworkState,
    RuntimeHealthCoordinator,
    SubscriptionState,
    TransportState,
)
from backend.app.runtime.power_policy import PowerAndSleepMonitor
from backend.app.runtime.security import (
    RedactingLogFilter,
    RemoteAccessManager,
    _extract_hostname_without_port,
    _parse_ip_clean,
    build_security_headers,
    collect_known_secrets,
    is_allowed_remote_client_ip,
    normalize_allowed_peer_ips,
    parse_dotenv_content,
    redact_payload,
    redact_runtime_text,
    redact_url_query_secrets,
    render_hardened_html,
    validate_bind_host,
    wrap_server_tls,
)
from backend.app.runtime.stage_b_setup import StageBSetupCoordinator
from backend.app.runtime.supervisor import TradeLensSupervisor, build_redacted_logger
from backend.app.core.historical_research_service import HistoricalResearchService


class ThreadingTradeLensServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class TradeLensAppRuntime:
    """Encapsulates broker provider, 7-signal safety state, power monitor, and remote auth."""

    def __init__(
        self,
        state_dir: Optional[Path | str] = None,
        provider: Optional[Any] = None,
        fallback_provider: Optional[Any] = None,
        remote_access: Optional[RemoteAccessManager] = None,
        health_coordinator: Optional[RuntimeHealthCoordinator] = None,
        power_monitor: Optional[PowerAndSleepMonitor] = None,
        ledger: Optional[Any] = None,
        ledger_path: Optional[Path | str] = None,
        historical_dir: Optional[Path | str] = None,
        allowed_vpn_cidrs: Optional[List[str]] = None,
        allow_sample_fallback: Optional[bool] = None,
        freshness_ttl_seconds: float = 15.0,
        environ: Optional[Dict[str, str]] = None,
        allowed_peer_ips: Optional[List[str]] = None,
        stage_b_progress_path: Optional[Path | str] = None,
        ws_feed: Optional[AngelOneSmartWebSocketFeed] = None,
        ws_transport_factory: Optional[Callable[..., Any]] = None,
        ws_clock: Optional[Callable[[], datetime]] = None,
        ws_mono_clock: Optional[Callable[[], float]] = None,
        enable_startup_eod_recovery: Optional[bool] = None,
        eod_fetcher: Optional[Callable[[str, Path], Dict[str, Any]]] = None,
        eod_recovery_debounce_seconds: float = 30.0,
        eod_resume_poll_interval_seconds: float = 300.0,
    ) -> None:
        self.environ = dict(environ) if environ is not None else read_env_dict()
        self.state_dir = Path(
            state_dir
            or self.environ.get("TRADELENS_RUNTIME_STATE_DIR")
            or (REPO_ROOT / "runtime_state")
        )
        self.state_dir.mkdir(parents=True, exist_ok=True)

        self.provider = provider or AngelOneSmartAPIProvider(
            api_key=self.environ.get("ANGEL_API_KEY"),
            client_code=self.environ.get("ANGEL_CLIENT_CODE"),
            password=self.environ.get("ANGEL_PASSWORD"),
            totp_secret=self.environ.get("ANGEL_TOTP_SECRET"),
        )
        self.fallback_provider = fallback_provider or SampleUniverseProvider()
        from backend.app.brokers.adapters.groww_adapter import GrowwBrokerAdapter
        from backend.app.brokers.adapters.zerodha_adapter import ZerodhaBrokerAdapter

        self.groww_adapter = GrowwBrokerAdapter(environ=self.environ)
        self.zerodha_adapter = ZerodhaBrokerAdapter(environ=self.environ)
        self.ledger = ledger or ledger_manager
        self.ledger_path = Path(ledger_path or (REPO_ROOT / "backend" / "app" / "data" / "ledger_store.json"))
        self.historical_dir = Path(historical_dir or (REPO_ROOT / "data" / "historical"))

        env_cidrs = [
            c.strip()
            for c in self.environ.get("TRADELENS_ALLOWED_VPN_CIDRS", "").split(",")
            if c.strip()
        ]
        env_peers = [
            p.strip()
            for p in self.environ.get("TRADELENS_ALLOWED_PEER_IPS", "").split(",")
            if p.strip()
        ]
        env_hosts = [
            h.strip()
            for h in self.environ.get("TRADELENS_ALLOWED_HOSTS", "").split(",")
            if h.strip()
        ]
        env_origins = [
            o.strip()
            for o in self.environ.get("TRADELENS_ALLOWED_ORIGINS", "").split(",")
            if o.strip()
        ]
        effective_cidrs = allowed_vpn_cidrs if allowed_vpn_cidrs is not None else env_cidrs
        effective_peers = normalize_allowed_peer_ips(
            allowed_peer_ips if allowed_peer_ips is not None else env_peers
        )
        bind_host_env = self.environ.get("TRADELENS_BIND_HOST", "").strip()
        remote_mode_env = self.environ.get("TRADELENS_REMOTE_ACCESS_ENABLED", "0").strip() == "1"
        remote_mode = remote_mode_env or bool(effective_cidrs) or bool(effective_peers) or (
            bool(bind_host_env) and bind_host_env.lower() not in {"127.0.0.1", "::1", "localhost"}
        )
        self.remote_access = remote_access or RemoteAccessManager(
            state_path=self.state_dir / "remote_auth.json",
            owner_secret=self.environ.get("TRADELENS_OWNER_SECRET"),
            allowed_vpn_cidrs=effective_cidrs,
            allowed_peer_ips=effective_peers,
            allowed_hosts=env_hosts,
            allowed_origins=env_origins,
            require_auth_on_loopback=self.environ.get("TRADELENS_REQUIRE_LOCAL_AUTH", "0") == "1",
            state_hmac_secret=self.environ.get("TRADELENS_STATE_HMAC_SECRET"),
            remote_mode_enabled=remote_mode,
        )

        self.health = health_coordinator or RuntimeHealthCoordinator(
            freshness_ttl_seconds=freshness_ttl_seconds
        )
        self.health.order_execution_enabled = False
        self.health.remote_access_manager = self.remote_access

        self.power_monitor = power_monitor or PowerAndSleepMonitor(
            heartbeat_path=self.state_dir / "heartbeat.json",
            on_unexpected_sleep=self._handle_unexpected_sleep,
        )
        if getattr(self.power_monitor, "_on_unexpected_sleep", None) is None:
            self.power_monitor._on_unexpected_sleep = self._handle_unexpected_sleep

        if allow_sample_fallback is None:
            self.allow_sample_fallback = self.environ.get("TRADELENS_ALLOW_SIMULATED_FALLBACK", "0") == "1"
        else:
            self.allow_sample_fallback = allow_sample_fallback

        self._lock = threading.RLock()
        self._health_lock = threading.RLock()
        self._eod_recovery_lock = threading.Lock()
        self._eod_recovery_stop = threading.Event()
        self._eod_recovery_thread: Optional[threading.Thread] = None
        self._eod_resume_watcher_thread: Optional[threading.Thread] = None
        self._last_eod_recovery_trigger_mono: float = 0.0
        self._eod_recovery_debounce_seconds: float = max(0.0, float(eod_recovery_debounce_seconds))
        self._eod_resume_poll_interval_seconds: float = max(0.05, float(eod_resume_poll_interval_seconds))
        self._eod_fetcher = eod_fetcher
        if self.environ.get("TRADELENS_DISABLE_STARTUP_EOD_RECOVERY", "0") == "1":
            self._enable_eod_recovery = False
        elif enable_startup_eod_recovery is not None:
            self._enable_eod_recovery = bool(enable_startup_eod_recovery)
        else:
            self._enable_eod_recovery = self.environ.get("TRADELENS_ENABLE_STARTUP_EOD_RECOVERY", "0") == "1"
        self._auth_lock = threading.RLock()
        self._universe_lock = threading.Lock()
        self._universe_cache: Optional[List[Dict[str, Any]]] = None
        self._universe_cache_at: float = 0.0
        self._universe_cache_ttl_seconds: float = max(5.0, float(freshness_ttl_seconds))
        self._universe_inflight_event: Optional[threading.Event] = None
        self._universe_inflight_result: List[Dict[str, Any]] = []
        self.stage_b_setup = StageBSetupCoordinator(
            repo_root=REPO_ROOT,
            state_dir=self.state_dir,
            progress_path=stage_b_progress_path,
            remote_access=self.remote_access,
            environ=self.environ,
        )
        self.research_service = HistoricalResearchService()
        self.chart_service = ChartOHLCVService(
            state_dir=self.state_dir,
            historical_store=self.research_service.store,
            clock=lambda: IndianMarketSessionClock.to_ist(self.health._now()),
        )
        from backend.app.runtime.research_exports import ResearchExportService
        self.research_exports = ResearchExportService(
            repo_root=REPO_ROOT,
            audit_log_path=self.state_dir / "research_export_audit.jsonl",
            environ=self.environ,
        )
        from backend.app.core.public_nse_eod import PublicNseEodService
        self.public_nse_eod = PublicNseEodService(environ=self.environ)
        self._public_nse_eod_by_source: Dict[str, PublicNseEodService] = {
            "original_10": self.public_nse_eod,
        }
        from backend.app.core.market_intelligence import ARCHIVE_SOURCES, MarketIntelligenceService
        self.market_intelligence = MarketIntelligenceService(environ=self.environ)
        self._market_intelligence_by_source: Dict[str, MarketIntelligenceService] = {
            "original_10": self.market_intelligence,
        }
        from backend.app.core.personal_watchlist import PersonalWatchlistStore
        self.personal_watchlist = PersonalWatchlistStore(state_dir=self.state_dir)
        from backend.app.core.recommendation_journal import (
            JOURNAL_DB_FILENAME,
            RecommendationJournal,
        )
        self.recommendation_journal = RecommendationJournal(self.state_dir / JOURNAL_DB_FILENAME)
        if isinstance(self.provider, AngelOneSmartAPIProvider) and getattr(self.provider, "_candle_scheduler", None) is None:
            from backend.app.data.candle_cache import HistoricalRequestScheduler, LocalCandleCache
            self.provider._candle_scheduler = HistoricalRequestScheduler(
                cache=LocalCandleCache(self.state_dir / "candle_cache")
            )
        self.httpd: Optional[ThreadingTradeLensServer] = None
        self.logger = self._setup_logger()
        self.ws_logger = build_redacted_logger(
            f"tradelens.ws_feed.{id(self)}",
            self.state_dir / "feed_diagnostics.log",
            extra_secrets_provider=self._collect_all_secrets,
        )
        self._ws_transport_factory = ws_transport_factory
        from backend.app.core.symbol_subscription import SymbolSubscriptionManager

        self.subscription_manager = SymbolSubscriptionManager(
            freshness_ttl_seconds=float(getattr(self.health, "freshness_ttl_seconds", 15.0)),
        )
        self.ws_feed = ws_feed or AngelOneSmartWebSocketFeed(
            on_transport_state=self._on_ws_transport_state,
            on_subscription_state=self._on_ws_subscription_state,
            on_tick=self._on_ws_tick,
            on_heartbeat_pong=self._on_ws_heartbeat_pong,
            on_auth_expired=self._on_ws_auth_expired,
            on_packet_rejected=self._on_ws_packet_rejected,
            on_subscription_ack=self._on_ws_subscription_ack,
            transport_factory=ws_transport_factory,
            logger=self.ws_logger,
            clock=ws_clock or (lambda: self.health._now()),
            mono_clock=ws_mono_clock,
        )
        if self.remote_access.remote_mode_enabled and not self.remote_access.allowed_peer_ips:
            self.logger.warning(
                "SECURITY_ADVISORY: remote mode enabled without TRADELENS_ALLOWED_PEER_IPS; "
                "pin the exact approved Office Mac Tailscale IP before live provisioning."
            )
        self._startup_init()

    @property
    def order_execution_enabled(self) -> bool:
        """Order execution is permanently disabled in TradeLens AI."""
        return False

    def get_market_intelligence_service(self, archive_source: str = "original_10"):
        from backend.app.core.market_intelligence import ARCHIVE_SOURCES, MarketIntelligenceService
        if archive_source not in ARCHIVE_SOURCES:
            raise ValueError(f"Unsupported archive_source: {archive_source!r}")
        if archive_source not in self._market_intelligence_by_source:
            self._market_intelligence_by_source[archive_source] = MarketIntelligenceService(
                data_root=self.market_intelligence.data_root,
                environ=self.environ,
                archive_source=archive_source,
            )
        return self._market_intelligence_by_source[archive_source]

    def default_eod_archive_source(self) -> str:
        """Select the freshest locally available verified NSE EOD archive without fallback fabrication."""
        from backend.app.core.market_intelligence import ARCHIVE_SOURCES
        for candidate in ("candidate_34", "candidate_32", "candidate_30", "original_10"):
            if candidate not in ARCHIVE_SOURCES:
                continue
            svc = self.get_public_nse_eod_service(candidate)
            idx_path, cm_path, _ = svc._paths()
            if idx_path.exists() and cm_path.exists():
                return candidate
        return "original_10"

    def get_public_nse_eod_service(self, archive_source: str = "original_10"):
        from backend.app.core.market_intelligence import ARCHIVE_SOURCES
        from backend.app.core.public_nse_eod import PublicNseEodService
        if archive_source not in ARCHIVE_SOURCES:
            raise ValueError(f"Unsupported archive_source: {archive_source!r}")
        if archive_source not in self._public_nse_eod_by_source:
            self._public_nse_eod_by_source[archive_source] = PublicNseEodService(
                data_root=self.public_nse_eod.data_root,
                environ=self.environ,
                archive_subdir=ARCHIVE_SOURCES[archive_source],
            )
        return self._public_nse_eod_by_source[archive_source]

    def get_personal_watchlist_view(
        self,
        archive_source: str = "original_10",
        session_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        snap = self.get_health_payload()
        signals = snap.get("signals") or {}
        live_eligible = (
            snap.get("data_status") == "LIVE"
            and signals.get("broker_auth_status") == "AUTHENTICATED"
        )
        live_quotes_by_symbol: Dict[str, Dict[str, Any]] = {}
        if live_eligible:
            with self._universe_lock:
                cached = list(self._universe_cache or [])
            for rec in cached:
                sym = str(rec.get("symbol") or "").strip().upper()
                if not sym:
                    continue
                cmp_val = rec.get("cmp")
                if cmp_val is None and rec.get("candles"):
                    cmp_val = rec["candles"][-1].get("close")
                if cmp_val is not None:
                    live_quotes_by_symbol[sym] = {
                        "cmp": cmp_val,
                        "change_pct": rec.get("live_change_pct"),
                        "exchange_time": signals.get("last_exchange_timestamp"),
                    }
        return self.personal_watchlist.build_enriched_view(
            archive_source=archive_source,
            session_date=session_date,
            eod_lookup_fn=lambda src, dt: self.get_market_intelligence_service(src).generate_report(
                session_date=dt,
                limit=5000,
            ),
            live_snapshot=snap,
            live_quotes_by_symbol=live_quotes_by_symbol,
        )

    def _collect_all_secrets(self) -> List[str]:
        secrets_list = list(
            collect_known_secrets(
                environ=self.environ,
                extra_secrets=self.remote_access.active_ephemeral_secrets(),
            )
        )
        for attr in ("jwt_token", "feed_token", "refresh_token", "api_key", "password", "totp_secret"):
            val = getattr(self.provider, attr, None)
            if isinstance(val, str) and val:
                secrets_list.append(val)
        if hasattr(self, "zerodha_adapter"):
            secrets_list.extend(self.zerodha_adapter.active_secrets())
        if hasattr(self, "groww_adapter"):
            secrets_list.extend(self.groww_adapter.active_secrets())
        return secrets_list

    def _setup_logger(self) -> logging.Logger:
        logger = logging.getLogger(f"tradelens.api.{id(self)}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for h in list(logger.handlers):
            logger.removeHandler(h)
        handler = logging.StreamHandler(sys.stderr)
        handler.addFilter(RedactingLogFilter(extra_secrets_provider=self._collect_all_secrets))
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
        return logger

    _VALID_TRANSPORT_STATES = {
        TransportState.SOCKET_CONNECTING,
        TransportState.SOCKET_CONNECTED,
        TransportState.SOCKET_DISCONNECTED,
        TransportState.SOCKET_RECONNECTING,
    }
    _VALID_SUBSCRIPTION_STATES = {
        SubscriptionState.UNSUBSCRIBED,
        SubscriptionState.SUBSCRIBING,
        SubscriptionState.SUBSCRIBED,
        SubscriptionState.SUBSCRIPTION_FAILED,
    }

    def _on_ws_transport_state(self, state_str: str, detail: str, conn_gen: int) -> None:
        safe_detail = redact_runtime_text(detail, environ=self.environ, extra_secrets=self._collect_all_secrets())
        if state_str not in self._VALID_TRANSPORT_STATES:
            return
        with self._health_lock:
            self.health.mark_ws_transport(state_str, detail=safe_detail, conn_gen=conn_gen)
        if state_str in (TransportState.SOCKET_DISCONNECTED, TransportState.SOCKET_RECONNECTING):
            self.subscription_manager.on_connection_lost(broker_id="angel_one")
        elif state_str == TransportState.SOCKET_CONNECTED:
            from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter

            adapter = AngelOneBrokerAdapter(provider=self.provider, ws_feed=self.ws_feed)
            self.subscription_manager.restore_on_reconnect(broker_id="angel_one", adapter=adapter)

    def _on_ws_subscription_ack(
        self,
        corr_id: str,
        ok: bool,
        tokens: Tuple[str, ...],
        reason: Optional[str],
        conn_gen: int,
    ) -> None:
        with self._health_lock:
            if conn_gen < self.health._active_ws_gen:
                return
        self.subscription_manager.handle_correlation_ack(
            broker_id="angel_one",
            correlation_id=corr_id,
            ok=ok,
            tokens=tokens,
            reason=reason,
        )

    def _on_ws_subscription_state(self, state_str: str, count: int, detail: str, conn_gen: int) -> None:
        safe_detail = redact_runtime_text(detail, environ=self.environ, extra_secrets=self._collect_all_secrets())
        if state_str not in self._VALID_SUBSCRIPTION_STATES:
            return
        with self._health_lock:
            self.health.mark_ws_subscription(state_str, count=count, detail=safe_detail, conn_gen=conn_gen)

    def _on_ws_heartbeat_pong(self, now_utc: datetime, conn_gen: int) -> None:
        with self._health_lock:
            self.health.mark_ws_heartbeat_pong(now_utc=now_utc, conn_gen=conn_gen)

    def _on_ws_packet_rejected(self, reason: str, conn_gen: int) -> None:
        safe_reason = redact_runtime_text(reason, environ=self.environ, extra_secrets=self._collect_all_secrets())
        with self._health_lock:
            self.health.mark_ws_packet_rejected(reason=safe_reason, conn_gen=conn_gen)

    def _on_ws_auth_expired(self, reason: str, conn_gen: int) -> None:
        safe_reason = redact_runtime_text(reason, environ=self.environ, extra_secrets=self._collect_all_secrets())
        with self._health_lock:
            if conn_gen < self.health._active_ws_gen:
                return
            if hasattr(self.provider, "is_authenticated"):
                self.provider.is_authenticated = False
            self.invalidate_universe_cache()
            self.health.mark_broker_auth_result(False, expired=True, reason=safe_reason)

    def _on_ws_tick(self, packet: Dict[str, Any], received_at_utc: datetime, conn_gen: int) -> None:
        with self._health_lock:
            if conn_gen < self.health._active_ws_gen:
                return
            now_utc = self.health._now()
        apply_fn = getattr(self.provider, "apply_ws_tick", None)
        resolved_sym: Optional[str] = None
        if callable(apply_fn):
            try:
                resolved_sym = apply_fn(packet, received_at_utc=received_at_utc)
            except Exception as exc:
                self.ws_logger.warning(
                    "Failed to apply WS tick to provider cache: %s",
                    redact_runtime_text(str(exc), environ=self.environ, extra_secrets=self._collect_all_secrets()),
                )
        exch_ts = packet.get("exchange_timestamp_utc")
        ltt_ts = packet.get("last_traded_timestamp_utc")
        with self._health_lock:
            tick_ok = self.health.record_market_data_tick(
                tick_timestamp=received_at_utc,
                now_utc=now_utc,
                exchange_timestamp=exch_ts,
                last_traded_timestamp=ltt_ts,
                source="WEBSOCKET_V2",
                conn_gen=conn_gen,
            )
        if tick_ok:
            chart_sym = resolved_sym or TOKEN_TO_SYMBOL.get(str(packet.get("token") or "").strip())
            if chart_sym:
                from backend.app.core.market_data_router import classify_nse_market_session

                meta = TOKEN_MAP.get(chart_sym) or {}
                self.subscription_manager.record_observation(
                    broker_id="angel_one",
                    symbol=chart_sym,
                    exchange="NSE",
                    token=str(packet.get("token") or "").strip() or None,
                    price=packet.get("last_traded_price"),
                    exchange_timestamp=packet.get("exchange_timestamp_utc"),
                    observation_timestamp=received_at_utc,
                    sequence_number=packet.get("sequence_number"),
                    is_heartbeat=False,
                    is_index_tick=bool(meta.get("is_index", False)),
                    market_session=classify_nse_market_session(),
                )
            if chart_sym and packet.get("last_traded_price"):
                try:
                    self.chart_service.record_ws_packet(
                        symbol=chart_sym,
                        ltp=float(packet["last_traded_price"]),
                        exchange_dt_utc=exch_ts,
                        volume=packet.get("volume_trade_for_the_day"),
                        is_index=bool(FNO_TOKEN_MAP.get(chart_sym, {}).get("is_index", False)),
                        exchange="NSE",
                    )
                except Exception:
                    pass

    def _start_ws_feed_locked(self) -> None:
        jwt_token = getattr(self.provider, "jwt_token", None) or ""
        feed_token = getattr(self.provider, "feed_token", None) or ""
        api_key = getattr(self.provider, "api_key", None) or ""
        client_code = getattr(self.provider, "client_code", None) or ""
        if not (jwt_token and feed_token):
            with self._health_lock:
                self.health.mark_ws_transport(
                    TransportState.SOCKET_DISCONNECTED,
                    detail="WebSocket V2 feed token missing after broker login.",
                )
                self.health.mark_ws_subscription(
                    SubscriptionState.UNSUBSCRIBED,
                    count=0,
                    detail="WebSocket subscriptions inactive without feed token.",
                )
            return

        sub_fn = getattr(self.provider, "get_ws_subscriptions", None)
        token_list = (
            list(sub_fn())
            if callable(sub_fn)
            else [{"exchangeType": 1, "tokens": ["99926000", "99926009", "99926037", "99919000"]}]
        )
        conn_gen = self.ws_feed.start(
            jwt_token=jwt_token,
            api_key=api_key,
            client_code=client_code,
            feed_token=feed_token,
            token_list=token_list,
            mode=MODE_QUOTE,
        )
        with self._health_lock:
            self.health.set_active_ws_generation(conn_gen)

    def invalidate_universe_cache(self) -> None:
        """Clear any cached stock-universe snapshot on sleep, outage, or auth change."""
        with self._universe_lock:
            self._universe_cache = None
            self._universe_cache_at = 0.0
        inv_fn = getattr(self.provider, "invalidate_universe_cache", None)
        if callable(inv_fn):
            inv_fn()

    def _handle_unexpected_sleep(self, drift_seconds: float, detected_at_iso: str) -> None:
        self.ws_feed.stop(reason="HOME_MAC_SLEEP", wait=False)
        with self._health_lock:
            self.health.mark_sleep_interruption(drift_seconds, detected_at_iso)
            # Invalidate cached quotes after unexpected Home Mac sleep
            if hasattr(self.provider, "cached_quotes"):
                self.provider.cached_quotes = {}
            self.invalidate_universe_cache()
        self.logger.warning(
            "Home Mac sleep interruption detected (%.1fs); broker WebSocket feed stopped and invalidated until refreshed.",
            drift_seconds,
        )
        if getattr(self, "_enable_eod_recovery", False):
            self.trigger_eod_recovery(reason="SYSTEM_RESUME")

    def trigger_eod_recovery(
        self,
        *,
        reason: str = "STARTUP",
        now_ist: Optional[datetime] = None,
    ) -> bool:
        """Start a non-blocking background EOD missing-session recovery worker if needed."""
        with self._eod_recovery_lock:
            if self._eod_recovery_stop.is_set():
                return False
            if self._eod_recovery_thread is not None and self._eod_recovery_thread.is_alive():
                return False
            now_mono = time.monotonic()
            if (
                reason != "STARTUP"
                and self._last_eod_recovery_trigger_mono > 0.0
                and (now_mono - self._last_eod_recovery_trigger_mono) < self._eod_recovery_debounce_seconds
            ):
                return False

            try:
                arch = self.default_eod_archive_source()
                svc = self.get_public_nse_eod_service(arch)
                st = svc.get_sync_status(
                    archive_source=arch,
                    sync_state_path=self.state_dir / "eod_sync_status.json",
                    now_ist=now_ist,
                )
                missing = list(st.get("missing_sessions") or [])
            except Exception as exc:
                self.logger.warning("EOD recovery pre-check failed (%s): %s", reason, exc)
                return False

            if not missing:
                return False

            self._last_eod_recovery_trigger_mono = now_mono
            self.logger.info(
                "Starting background EOD recovery (%s) for %d missing session(s): %s",
                reason,
                len(missing),
                ", ".join(missing),
            )
            t = threading.Thread(
                target=self._run_eod_recovery_worker,
                kwargs={"reason": reason, "now_ist": now_ist},
                name="tradelens-eod-recovery",
                daemon=True,
            )
            self._eod_recovery_thread = t
            t.start()
            return True

    def _run_eod_recovery_worker(
        self,
        *,
        reason: str,
        now_ist: Optional[datetime] = None,
    ) -> None:
        from backend.app.runtime.eod_sync import _default_nse_fetch, run_eod_sync

        fetcher = self._eod_fetcher or _default_nse_fetch
        try:
            res = run_eod_sync(
                data_root=self.public_nse_eod.data_root,
                state_dir=self.state_dir,
                fetcher=fetcher,
                now_ist=now_ist,
                on_sync_complete=lambda sync_res: self.capture_recommendation_snapshots(
                    archive_source=str(sync_res.get("archive_source") or "candidate_34"),
                    event_source="EOD_SYNC_COMPLETION",
                    generation_event_id=(
                        f"eod:{sync_res.get('archive_source') or 'candidate_34'}:"
                        f"{sync_res.get('last_validated_session_date') or 'none'}"
                    ),
                ),
            )
            self.logger.info(
                "Background EOD recovery (%s) finished: sync_state=%s imported=%s pending=%s",
                reason,
                res.get("sync_state"),
                res.get("imported_sessions"),
                res.get("pending_sessions"),
            )
        except Exception as exc:
            self.logger.warning("Background EOD recovery (%s) failed: %s", reason, exc)

    def _start_eod_resume_watcher(self) -> None:
        with self._eod_recovery_lock:
            if self._eod_recovery_stop.is_set():
                return
            if self._eod_resume_watcher_thread is not None and self._eod_resume_watcher_thread.is_alive():
                return
            t = threading.Thread(
                target=self._eod_resume_watcher_loop,
                name="tradelens-eod-resume-watcher",
                daemon=True,
            )
            self._eod_resume_watcher_thread = t
            t.start()

    def _eod_resume_watcher_loop(self) -> None:
        while not self._eod_recovery_stop.wait(self._eod_resume_poll_interval_seconds):
            if self._eod_recovery_stop.is_set():
                break
            try:
                self.power_monitor.record_tick(persist=True)
                self.trigger_eod_recovery(reason="RESUME_WATCHER")
            except Exception as exc:
                self.logger.warning("EOD resume watcher tick failed: %s", exc)

    def shutdown_eod_recovery(self, timeout: float = 2.0) -> None:
        self._eod_recovery_stop.set()
        for t in (self._eod_resume_watcher_thread, self._eod_recovery_thread):
            if t is not None and t.is_alive():
                t.join(timeout=timeout)

    def _startup_init(self) -> None:
        prior = self.power_monitor.inspect_previous_shutdown()
        self.power_monitor.record_tick(persist=True)
        # Never assume Angel One JWT survived reboot; wait for explicit auth/session check.
        self.health.verify_startup_dependencies(
            ledger_path=self.ledger_path,
            historical_dir=self.historical_dir,
            environ=self.environ,
            supervisor_ok=True,
            backend_http_ok=True,
            internet_ok=True if self.environ.get("TRADELENS_ASSUME_ONLINE_TEST") == "1" else False,
            prior_unclean_shutdown=bool(prior.get("unexpected_shutdown_detected", False)),
        )
        if getattr(self, "_enable_eod_recovery", False):
            self.trigger_eod_recovery(reason="STARTUP")
            self._start_eod_resume_watcher()

    def check_clock_and_power(self) -> Dict[str, Any]:
        with self._health_lock:
            self.power_monitor.record_tick(persist=True)
            return self.power_monitor.get_status()

    def authenticate_broker(self, verify_fresh_tick: bool = True) -> Dict[str, Any]:
        with self._auth_lock:
            with self._health_lock:
                self.health.mark_internet_status(True, "Broker authentication initiated on Home Mac.")
            try:
                ok = bool(self.provider.connect())
            except Exception as exc:
                self.ws_feed.stop(reason="AUTH_EXCEPTION", wait=False)
                with self._health_lock:
                    self.invalidate_universe_cache()
                    self.health.mark_broker_auth_result(
                        False, reason=f"Broker connect exception: {redact_runtime_text(str(exc), environ=self.environ)}"
                    )
                    return self.health.evaluate(power_status=self.power_monitor.get_status())

            if not ok or not getattr(self.provider, "is_authenticated", False):
                self.ws_feed.stop(reason="AUTH_FAILED", wait=False)
                with self._health_lock:
                    self.invalidate_universe_cache()
                    self.health.mark_broker_auth_result(
                        False,
                        reason="Angel One SmartAPI authentication failed or credentials unconfigured.",
                    )
                    return self.health.evaluate(power_status=self.power_monitor.get_status())

            with self._health_lock:
                self.invalidate_universe_cache()
                self.health.mark_broker_auth_result(True, reason="Angel One session authenticated explicitly by owner.")
            self._start_ws_feed_locked()
            if verify_fresh_tick and not self.ws_feed.is_running:
                self._refresh_live_quotes_locked()
            with self._health_lock:
                return self.health.evaluate(power_status=self.power_monitor.get_status())

    def logout_broker(self) -> Dict[str, Any]:
        """Explicitly clear local Angel One session tokens and stop WebSocket feed without affecting other brokers."""
        with self._auth_lock:
            self.ws_feed.stop(reason="USER_LOGOUT", wait=False)
            if self.provider is not None:
                if hasattr(self.provider, "jwt_token"):
                    self.provider.jwt_token = None
                if hasattr(self.provider, "feed_token"):
                    self.provider.feed_token = None
                if hasattr(self.provider, "is_authenticated"):
                    self.provider.is_authenticated = False
                if hasattr(self.provider, "cached_quotes"):
                    self.provider.cached_quotes = {}
                if hasattr(self.provider, "last_fetch_time"):
                    self.provider.last_fetch_time = 0
            with self._health_lock:
                self.invalidate_universe_cache()
                self.health.mark_broker_logged_out(
                    reason="Angel One session disconnected by user; explicit authentication required."
                )
                return self.health.evaluate(power_status=self.power_monitor.get_status())

    @staticmethod
    def _call_provider_no_reconnect(fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if not accepts_var_kw:
                kwargs = {k: v for k, v in kwargs.items() if k in params}
            if "_allow_reconnect" in params:
                kwargs = {**kwargs, "_allow_reconnect": False}
        except (TypeError, ValueError):
            pass
        return fn(*args, **kwargs)

    def _refresh_live_quotes_locked(self) -> bool:
        with self._auth_lock:
            if not getattr(self.provider, "is_authenticated", False):
                return False
            prev_fetch_time = getattr(self.provider, "last_fetch_time", None)
            call_started = time.time()
            try:
                quotes = self._call_provider_no_reconnect(self.provider.fetch_live_quotes)
                # Detect if provider internally downgraded due to 401/403 expiry
                if not getattr(self.provider, "is_authenticated", False):
                    self.ws_feed.stop(reason="AUTH_EXPIRED", wait=False)
                    with self._health_lock:
                        self.invalidate_universe_cache()
                        self.health.mark_broker_auth_result(
                            False, expired=True, reason="Angel One HTTP 401/403 token expired."
                        )
                    return False
                after_fetch_time = getattr(self.provider, "last_fetch_time", None)
                # AngelOneSmartAPIProvider catches network/HTTP errors and returns stale cached_quotes without advancing last_fetch_time
                if (
                    prev_fetch_time is not None
                    and prev_fetch_time > 0
                    and (call_started - prev_fetch_time) >= 2.5
                    and after_fetch_time == prev_fetch_time
                ):
                    with self._health_lock:
                        self.invalidate_universe_cache()
                        self.health.mark_broker_api_outage(
                            reason="Broker quote poll returned unchanged cache without advancing fetch timestamp (outage/network error)."
                        )
                    return False
                if quotes:
                    with self._health_lock:
                        # REST snapshot is strictly separate from continuous WebSocket V2 LIVE readiness.
                        self.health.mark_rest_snapshot(
                            has_data=True,
                            detail="REST snapshot fetched explicitly (does not substitute for continuous WebSocket V2 stream).",
                        )
                    return True
                with self._health_lock:
                    self.invalidate_universe_cache()
                    self.health.mark_broker_api_outage(reason="Angel One returned empty quote payload.")
                return False
            except urllib.error.HTTPError as he:
                with self._health_lock:
                    self.invalidate_universe_cache()
                    if he.code in (401, 403):
                        self.ws_feed.stop(reason=f"AUTH_HTTP_{he.code}", wait=False)
                        self.health.mark_broker_auth_result(False, expired=True, reason=f"Angel One HTTP {he.code} expired.")
                    elif he.code == 429:
                        self.health.mark_broker_api_outage(rate_limited=True, reason="Angel One rate limit HTTP 429.")
                    else:
                        self.health.mark_broker_api_outage(reason=f"Angel One HTTP {he.code} error.")
                return False
            except Exception as exc:
                with self._health_lock:
                    self.invalidate_universe_cache()
                    self.health.mark_broker_api_outage(
                        reason=f"Broker API quote fetch failed: {redact_runtime_text(str(exc), environ=self.environ)}"
                    )
                return False

    def _clone_universe_records(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        re_seal = getattr(self.provider, "_seal_returned_stock_records", None)
        if callable(re_seal):
            return list(re_seal(records))
        return [dict(item) for item in records]

    def _fetch_live_universe_cached(self) -> List[Dict[str, Any]]:
        """Coalesce concurrent stock-universe fetches and serve bounded TTL cache."""
        wait_event: Optional[threading.Event] = None
        leader_event: Optional[threading.Event] = None

        with self._universe_lock:
            now_mono = time.monotonic()
            if (
                self._universe_cache is not None
                and (now_mono - self._universe_cache_at) < self._universe_cache_ttl_seconds
            ):
                return self._clone_universe_records(self._universe_cache)
            if self._universe_inflight_event is not None:
                wait_event = self._universe_inflight_event
            else:
                leader_event = threading.Event()
                self._universe_inflight_event = leader_event
                self._universe_inflight_result = []

        if wait_event is not None:
            finished = wait_event.wait(timeout=30.0)
            with self._universe_lock:
                if not finished:
                    return []
                if self._universe_cache is not None:
                    return self._clone_universe_records(self._universe_cache)
                return self._clone_universe_records(self._universe_inflight_result)

        assert leader_event is not None
        stocks: List[Dict[str, Any]] = []
        try:
            stocks = list(self._call_provider_no_reconnect(self.provider.get_all_stocks) or [])
        except Exception as exc:
            self.logger.warning(
                "Stock universe fetch failed without dropping health endpoint: %s",
                redact_runtime_text(str(exc), environ=self.environ),
            )
            stocks = []
        finally:
            with self._universe_lock:
                still_auth = bool(getattr(self.provider, "is_authenticated", False))
                if stocks and still_auth:
                    snapshot = [dict(item) for item in stocks]
                    self._universe_cache = snapshot
                    self._universe_cache_at = time.monotonic()
                    self._universe_inflight_result = snapshot
                else:
                    self._universe_cache = None
                    self._universe_cache_at = 0.0
                    self._universe_inflight_result = []
                if self._universe_inflight_event is leader_event:
                    self._universe_inflight_event = None
            leader_event.set()
        return self._clone_universe_records(stocks)

    def _sync_rest_auth_expiration_locked(self) -> None:
        """Synchronize health coordinator when provider REST auth is invalidated out-of-band."""
        if (
            self.health.broker_auth_status == BrokerAuthState.AUTHENTICATED
            and not getattr(self.provider, "is_authenticated", False)
        ):
            err = getattr(self.provider, "last_auth_error", None)
            reason = (
                (err.get("message") or f"Angel One REST session expired ({err.get('error_code')}).")
                if isinstance(err, dict)
                else "Angel One REST session expired or invalidated."
            )
            self.invalidate_universe_cache()
            self.health.mark_broker_auth_result(
                False,
                expired=True,
                reason=reason,
                ws_still_active=self.ws_feed.is_running,
            )

    def _active_stock_universe(self) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        with self._health_lock:
            self._sync_rest_auth_expiration_locked()
            power_status = self.check_clock_and_power()
            eligible = bool(
                getattr(self.provider, "is_authenticated", False)
                and self.health.broker_auth_status == BrokerAuthState.AUTHENTICATED
                and self.health.network_connectivity == NetworkState.ONLINE
            )
            if not eligible:
                self.invalidate_universe_cache()
                snap = self.health.evaluate(power_status=power_status)
                fallback_on = self.allow_sample_fallback
                need_rest_snapshot = False
            else:
                snap = self.health.evaluate(power_status=power_status)
                fallback_on = False
                need_rest_snapshot = (
                    snap["data_status"] != "LIVE"
                    and not self.ws_feed.is_running
                )

        if not eligible:
            if fallback_on:
                stocks = self.fallback_provider.get_all_stocks()
                snap["data_status"] = "SIMULATED"
                return stocks, snap
            return [], snap

        if need_rest_snapshot:
            self._refresh_live_quotes_locked()
            with self._health_lock:
                power_status = self.check_clock_and_power()
                snap = self.health.evaluate(power_status=power_status)

        if snap["data_status"] != "LIVE":
            self.invalidate_universe_cache()
            return [], snap

        stocks = self._fetch_live_universe_cached()
        with self._health_lock:
            if not getattr(self.provider, "is_authenticated", False):
                self._sync_rest_auth_expiration_locked()
                snap = self.health.evaluate(power_status=self.check_clock_and_power())
                return [], snap
            snap = self.health.evaluate(power_status=self.check_clock_and_power())
            return stocks, snap

    @staticmethod
    def _describe_data_source(data_status: str) -> str:
        if data_status == "LIVE":
            return "LIVE Angel One SmartWebSocket V2"
        if data_status == "REST_SNAPSHOT":
            return "Angel One REST Snapshot (Not Continuous Stream)"
        if data_status == "STALE":
            return "STALE Angel One Feed (Last Packet Exceeded TTL)"
        if data_status == "SIMULATED":
            return "SIMULATED Benchmark Universe"
        return "UNAVAILABLE (Fail-Closed Safety Mode)"

    def get_health_payload(self) -> Dict[str, Any]:
        with self._health_lock:
            self._sync_rest_auth_expiration_locked()
            power_status = self.check_clock_and_power()
            eval_snap = self.health.evaluate(power_status=power_status)
            ws_diag = dict(self.ws_feed.get_diagnostics())
            ws_diag["rest_snapshot_timestamp"] = eval_snap["signals"].get("last_rest_snapshot_timestamp")
            ws_diag["last_auth_error"] = getattr(self.provider, "last_auth_error", None)
            ws_diag["last_rest_error"] = getattr(self.provider, "last_rest_error", None)
            eval_snap.update(
                {
                    "status": "ok" if eval_snap["engine_status"] == "LIVE" else eval_snap["engine_status"].lower(),
                    "service": "TradeLens AI Home Market Engine",
                    "data_source": self._describe_data_source(eval_snap["data_status"]),
                    "order_execution_enabled": False,
                    "proves_live_market_data": False,
                    "feed_diagnostics": ws_diag,
                    "server_time": datetime.now(timezone.utc).isoformat(),
                    "version": "1.1.0",
                }
            )
            return redact_payload(
                eval_snap,
                extra_secrets=self._collect_all_secrets(),
                environ=self.environ,
            )

    def get_candle_coverage_payload(
        self,
        *,
        timeframe: str = "ONE_DAY",
        strategy: Optional[str] = None,
        required_candle_count: Optional[int] = None,
        freshness_max_age_seconds: Optional[float] = None,
        universe_override: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Read-only LocalCandleCache coverage report for the active equity universe."""
        from backend.app.data.candle_cache import (
            HistoricalRequestScheduler,
            LocalCandleCache,
            compute_universe_candle_coverage,
        )

        allowed_tf = {"ONE_DAY", "ONE_HOUR", "THIRTY_MINUTE", "FIFTEEN_MINUTE", "FIVE_MINUTE", "ONE_MINUTE"}
        tf = str(timeframe or "ONE_DAY").strip().upper()
        if tf not in allowed_tf:
            raise ValueError(f"Unsupported timeframe '{timeframe}'.")

        if universe_override is not None:
            universe = list(universe_override)
        else:
            universe = sorted(
                [
                    {
                        "symbol": sym,
                        "token": str(meta.get("token") or sym),
                        "exchange": str(meta.get("exchange") or "NSE"),
                    }
                    for sym, meta in FNO_TOKEN_MAP.items()
                    if not meta.get("is_index")
                ],
                key=lambda item: item["symbol"],
            )

        cache = LocalCandleCache(self.state_dir / "candle_cache")
        scheduler = getattr(self.provider, "_candle_scheduler", None)
        if scheduler is None:
            scheduler = HistoricalRequestScheduler(cache=cache)

        last_auth_err = getattr(self.provider, "last_auth_error", None)
        last_rest_err = getattr(self.provider, "last_rest_error", None)
        last_err_cat = last_rest_err.get("category") if isinstance(last_rest_err, dict) else None
        cov = compute_universe_candle_coverage(
            cache,
            scheduler,
            universe,
            provider="angel_one",
            timeframe=tf,
            strategy=strategy,
            required_candle_count=required_candle_count,
            user_threshold_mode=(required_candle_count is not None and not (strategy or "").strip()),
            broker_authenticated=bool(getattr(self.provider, "is_authenticated", False)),
            last_error_category=last_err_cat,
            last_auth_error=last_auth_err if isinstance(last_auth_err, dict) else None,
            last_rest_error=last_rest_err if isinstance(last_rest_err, dict) else None,
            freshness_max_age_seconds=freshness_max_age_seconds,
        )
        cov["cache_only"] = True
        cov["order_execution_enabled"] = False
        return redact_payload(
            cov,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_brokers_status_payload(self) -> Dict[str, Any]:
        from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
        from backend.app.brokers.contracts import ProviderId
        from backend.app.brokers.registry import build_default_broker_registry

        with self._health_lock:
            power_status = self.check_clock_and_power()
            eval_snap = self.health.evaluate(power_status=power_status)

        registry = build_default_broker_registry()
        angel_adapter = AngelOneBrokerAdapter(
            provider=self.provider,
            ws_feed=self.ws_feed,
            health_snapshot=eval_snap,
        )
        providers_payload: List[Dict[str, Any]] = []
        for desc in registry.list_providers():
            if desc.provider_id is ProviderId.ANGEL_ONE:
                providers_payload.append(angel_adapter.inspect_status(health_snapshot=eval_snap))
            elif desc.provider_id is ProviderId.GROWW:
                providers_payload.append(self.groww_adapter.inspect_status())
            elif desc.provider_id is ProviderId.ZERODHA:
                providers_payload.append(self.zerodha_adapter.inspect_status())

        preferences = self._load_broker_preferences()
        preference_eligibility = self._compute_preference_eligibility(providers_payload)

        from backend.app.core.market_data_router import (
            MarketDataSourceRouter,
            build_broker_capability_matrix,
        )

        capability_matrix = build_broker_capability_matrix(providers_payload)
        eod_archive = self.default_eod_archive_source()
        eod_latest: Optional[str] = None
        try:
            eod_svc = self.get_public_nse_eod_service(eod_archive)
            sync_state_path = self.state_dir / "eod_sync_status.json"
            sync_st = eod_svc.get_sync_status(archive_source=eod_archive, sync_state_path=sync_state_path)
            if sync_st.get("validation_status") == "VALIDATED":
                eod_latest = sync_st.get("last_imported_session_date") or sync_st.get("last_validated_session_date")
        except Exception:
            eod_latest = None
        router = MarketDataSourceRouter(
            selected_broker=preferences.get("market_data"),
            capability_matrix=capability_matrix,
            eod_archive_source=eod_archive,
            eod_latest_session=eod_latest,
        )

        payload = {
            "order_execution_enabled": False,
            "auto_broker_auth": False,
            "read_only": True,
            "selected_broker": preferences.get("market_data"),
            "evaluated_at_utc": eval_snap.get("evaluated_at_utc"),
            "providers": providers_payload,
            "preferences": preferences,
            "preference_eligibility": preference_eligibility,
            "market_data_routing": {
                "status": router.resolve_global_status(),
                "capability_matrix": capability_matrix,
            },
        }
        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_symbol_coverage_payload(
        self,
        *,
        symbols: Sequence[str],
        exchange: str = "NSE",
    ) -> Dict[str, Any]:
        """Read-only per-symbol live quote coverage (zero broker logins or external API calls)."""
        from backend.app.core.market_data_router import (
            build_symbol_coverage_summary,
            evaluate_symbol_live_coverage,
        )

        status_payload = self.get_brokers_status_payload()
        routing_st = (status_payload.get("market_data_routing") or {}).get("status") or {}
        cap_matrix = (status_payload.get("market_data_routing") or {}).get("capability_matrix") or {}
        selected = routing_st.get("selected_broker")
        market_session = str(routing_st.get("market_session") or "MARKET_CLOSED")
        hist = routing_st.get("historical_fallback") or {}
        eod_latest = hist.get("exchange_session_date")

        sel_info = cap_matrix.get(selected) if selected else {}
        sel_authed = bool((sel_info or {}).get("authenticated", False))
        sel_caps = (sel_info or {}).get("capabilities") or {}
        live_cap = str(sel_caps.get("live_quote") or "NOT_SUPPORTED")
        ws_connected = False
        sub_symbols: set[str] = set()
        cached_quotes: Dict[str, Any] = {}
        if selected == "angel_one":
            with self._health_lock:
                snap = self.health.evaluate(power_status=self.check_clock_and_power())
            sig = snap.get("signals") or {}
            ws_connected = str(sig.get("transport_status") or "") == "SOCKET_CONNECTED"
            raw_cached = getattr(self.provider, "cached_quotes", None)
            if isinstance(raw_cached, dict):
                cached_quotes = raw_cached
            if self.ws_feed is not None:
                tok_list = getattr(self.ws_feed, "_token_list", None)
                if isinstance(tok_list, list):
                    for item in tok_list:
                        if isinstance(item, dict) and item.get("symbol"):
                            sub_symbols.add(str(item["symbol"]).strip().upper())

        now_utc = datetime.now(timezone.utc)
        sub_snap = self.subscription_manager.snapshot(selected_broker=selected, market_session=market_session)
        sub_by_sym = {
            (str(item.get("exchange") or "NSE").upper(), str(item.get("symbol") or "").upper()): item
            for item in sub_snap.get("subscriptions", [])
        }
        requested_list = list(symbols)
        for item in sub_snap.get("subscriptions", []):
            s = str(item.get("symbol") or "").strip().upper()
            if s and s not in requested_list:
                requested_list.append(s)

        records: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for raw_sym in requested_list:
            sym = str(raw_sym or "").strip().upper()
            if not sym or sym in seen:
                continue
            seen.add(sym)
            sub_item = sub_by_sym.get((exchange.upper(), sym))
            tok_ok = True
            if selected:
                tok_res = self.subscription_manager._resolver.resolve(
                    broker_id=selected,
                    symbol=sym,
                    exchange=exchange,
                )
                tok_ok = tok_res.ok

            q = cached_quotes.get(sym) if isinstance(cached_quotes.get(sym), dict) else None
            obs: Optional[Dict[str, Any]] = None
            if q is not None:
                obs = {
                    "price": q.get("ltp") if q.get("ltp") is not None else q.get("value"),
                    "observation_timestamp": q.get("received_at_utc") or q.get("receipt_timestamp"),
                    "exchange_timestamp": q.get("exchange_timestamp_utc") or q.get("source_timestamp"),
                    "source": q.get("source") or f"{str(selected).upper()}_WS",
                }
            # Note: heartbeats NEVER populate cached_quotes and NEVER prove fresh symbol data.
            rec = evaluate_symbol_live_coverage(
                symbol=sym,
                exchange=exchange,
                selected_broker=selected,
                authenticated=sel_authed,
                broker_capability=live_cap if selected else "UNVERIFIED",
                ws_connected=ws_connected,
                subscribed=(sym in sub_symbols) or (obs is not None) or (
                    sub_item is not None and sub_item.get("state") in {
                        "SUBSCRIPTION_PENDING",
                        "SUBSCRIPTION_ACKNOWLEDGED",
                        "WAITING_FOR_FIRST_TICK",
                        "LIVE_DATA_READY",
                        "LIVE_DATA_STALE",
                    }
                ),
                token_mapping_valid=tok_ok,
                observation=obs,
                market_session=market_session,
                freshness_ttl_seconds=float(getattr(self.health, "freshness_ttl_seconds", 15.0)),
                now_utc=now_utc,
                eod_latest_session=eod_latest,
            )
            rec["subscription_lifecycle_state"] = sub_item.get("state") if sub_item else "NOT_REQUESTED"
            rec["user_requested"] = sub_item is not None
            records.append(rec)

        return redact_payload(
            {
                "selected_broker": selected,
                "market_session": market_session,
                "historical_eod_session": eod_latest,
                "summary": build_symbol_coverage_summary(records),
                "symbols": records,
                "subscription_queue": sub_snap,
                "cross_broker_fallback_used": False,
                "auto_broker_auth": False,
                "read_only": True,
                "order_execution_enabled": False,
            },
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def _adapter_for_broker(self, broker_id: Optional[str], *, health_snapshot: Optional[Mapping[str, Any]] = None) -> Any:
        bid = str(broker_id or "").strip().lower()
        if bid == "angel_one":
            from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter

            return AngelOneBrokerAdapter(
                provider=self.provider,
                ws_feed=self.ws_feed,
                health_snapshot=health_snapshot,
            )
        if bid == "groww":
            return self.groww_adapter
        if bid == "zerodha":
            return self.zerodha_adapter
        return None

    def get_symbol_subscriptions_payload(self) -> Dict[str, Any]:
        status_payload = self.get_brokers_status_payload()
        routing_st = (status_payload.get("market_data_routing") or {}).get("status") or {}
        selected = routing_st.get("selected_broker")
        market_session = str(routing_st.get("market_session") or "MARKET_CLOSED")
        snap = self.subscription_manager.snapshot(selected_broker=selected, market_session=market_session)
        return redact_payload(
            snap,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def request_symbol_subscriptions(
        self,
        *,
        symbols: Sequence[str],
        exchange: str = "NSE",
    ) -> Dict[str, Any]:
        status_payload = self.get_brokers_status_payload()
        routing_st = (status_payload.get("market_data_routing") or {}).get("status") or {}
        cap_matrix = (status_payload.get("market_data_routing") or {}).get("capability_matrix") or {}
        selected = routing_st.get("selected_broker")
        sel_info = cap_matrix.get(selected) if selected else {}
        sel_authed = bool((sel_info or {}).get("authenticated", False))
        sel_caps = (sel_info or {}).get("capabilities") or {}
        cap_supported = str(sel_caps.get("websocket_streaming") or "") == "AVAILABLE" and selected == "angel_one"
        ws_connected = False
        with self._health_lock:
            health_snap = self.health.evaluate(power_status=self.check_clock_and_power())
        if selected == "angel_one":
            ws_connected = str((health_snap.get("signals") or {}).get("transport_status") or "") == "SOCKET_CONNECTED"
        adapter = self._adapter_for_broker(selected, health_snapshot=health_snap)
        baseline_tokens: List[str] = []
        if selected == "angel_one" and self.ws_feed is not None:
            for g in getattr(self.ws_feed, "_token_list", []) or []:
                if isinstance(g, Mapping):
                    baseline_tokens.extend(str(t).strip() for t in (g.get("tokens") or []) if str(t).strip())
        res = self.subscription_manager.request_subscriptions(
            selected_broker=selected,
            authenticated=sel_authed,
            capability_supported=cap_supported,
            ws_connected=ws_connected,
            symbols=symbols,
            exchange=exchange,
            adapter=adapter,
            baseline_tokens=baseline_tokens,
        )
        res["queue"] = self.subscription_manager.snapshot(
            selected_broker=selected,
            market_session=str(routing_st.get("market_session") or "MARKET_CLOSED"),
        )
        return redact_payload(res, extra_secrets=self._collect_all_secrets(), environ=self.environ)

    def unsubscribe_symbols(
        self,
        *,
        symbols: Sequence[str],
        exchange: str = "NSE",
    ) -> Dict[str, Any]:
        status_payload = self.get_brokers_status_payload()
        routing_st = (status_payload.get("market_data_routing") or {}).get("status") or {}
        selected = routing_st.get("selected_broker")
        with self._health_lock:
            health_snap = self.health.evaluate(power_status=self.check_clock_and_power())
        adapter = self._adapter_for_broker(selected, health_snapshot=health_snap)
        baseline_tokens = [
            str(meta.get("token") or "").strip()
            for meta in TOKEN_MAP.values()
            if isinstance(meta, Mapping) and str(meta.get("token") or "").strip()
        ] if selected == "angel_one" else []
        res = self.subscription_manager.unsubscribe_symbols(
            selected_broker=selected,
            symbols=symbols,
            exchange=exchange,
            adapter=adapter,
            baseline_tokens=baseline_tokens,
        )
        res["queue"] = self.subscription_manager.snapshot(
            selected_broker=selected,
            market_session=str(routing_st.get("market_session") or "MARKET_CLOSED"),
        )
        return redact_payload(res, extra_secrets=self._collect_all_secrets(), environ=self.environ)

    def get_equity_recommendations_payload(
        self,
        *,
        archive_source: str = "candidate_34",
        limit: Optional[int] = 20,
        min_turnover_cr: float = 1.0,
        include_rejected: bool = True,
        include_walkforward: bool = False,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return deterministic, evidence-backed NSE equity recommendations from verified EOD data."""
        from backend.app.core.equity_recommendations import evaluate_nse_equity_recommendations

        lim = None if limit is None else max(1, min(50, int(limit)))
        min_turn = max(0.0, float(min_turnover_cr))
        norm_search = None if search is None else (str(search).strip() or None)
        if norm_search is not None and len(norm_search) > 64:
            raise ValueError("search query must be at most 64 characters")
        svc = self.get_public_nse_eod_service(archive_source)
        payload = evaluate_nse_equity_recommendations(
            svc.data_root,
            archive_source=archive_source,
            limit=lim,
            min_turnover_cr=min_turn,
            include_rejected=include_rejected,
            include_walkforward=include_walkforward,
            search=norm_search,
        )
        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    _PREFERRED_BROKER_PURPOSES: Tuple[str, ...] = (
        "market_data",
        "live_quotes",
        "historical_candles",
        "portfolio_holdings",
        "open_positions",
    )

    def _broker_preferences_path(self) -> Path:
        return self.state_dir / "broker_preferences.json"

    def _load_broker_preferences(self) -> Dict[str, Optional[str]]:
        defaults: Dict[str, Optional[str]] = {p: None for p in self._PREFERRED_BROKER_PURPOSES}
        path = self._broker_preferences_path()
        if not path.exists():
            return defaults
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return defaults
        if not isinstance(raw, dict):
            return defaults
        for purpose in self._PREFERRED_BROKER_PURPOSES:
            val = raw.get(purpose)
            if isinstance(val, str) and val.strip():
                defaults[purpose] = val.strip().lower()
        return defaults

    @classmethod
    def _compute_preference_eligibility(
        cls,
        providers_payload: List[Dict[str, Any]],
    ) -> Dict[str, Dict[str, Dict[str, Any]]]:
        out: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for purpose in cls._PREFERRED_BROKER_PURPOSES:
            per_prov: Dict[str, Dict[str, Any]] = {}
            for prov in providers_payload:
                pid = str(prov.get("provider_id") or "")
                caps = prov.get("capabilities") if isinstance(prov.get("capabilities"), dict) else {}
                cap_state = str(caps.get(purpose) or "NOT_VERIFIED").upper()
                auth_ok = bool(prov.get("authenticated", False))
                conn_state = str(prov.get("connection_state") or "NOT_CONFIGURED").upper()
                if purpose == "market_data":
                    # Explicit broker selection is independent of authentication & never initiates login.
                    usable = True
                    reason = (
                        f"{prov.get('display_name', pid)} selected."
                        if auth_ok
                        else f"{prov.get('display_name', pid)} selectable (authentication required separately for live data)."
                    )
                elif cap_state != "SUPPORTED":
                    usable = False
                    reason = f"{prov.get('display_name', pid)} {purpose} capability is {cap_state}."
                elif not auth_ok:
                    usable = False
                    reason = f"{prov.get('display_name', pid)} must be authenticated first ({conn_state})."
                else:
                    usable = True
                    reason = f"{prov.get('display_name', pid)} verified and usable for {purpose}."
                per_prov[pid] = {
                    "usable": usable,
                    "capability_state": cap_state,
                    "connection_state": conn_state,
                    "reason": reason,
                }
            out[purpose] = per_prov
        return out

    def set_broker_preference(self, *, purpose: str, provider_id: Optional[str]) -> Dict[str, Any]:
        clean_purpose = str(purpose or "").strip().lower()
        if clean_purpose not in self._PREFERRED_BROKER_PURPOSES:
            raise ValueError(
                f"Invalid preference purpose '{purpose}'. Allowed: {', '.join(self._PREFERRED_BROKER_PURPOSES)}."
            )

        clean_prov: Optional[str] = None
        if provider_id is not None and str(provider_id).strip():
            clean_prov = str(provider_id).strip().lower()

        status_payload = self.get_brokers_status_payload()
        eligibility = status_payload.get("preference_eligibility") or {}
        if clean_prov is not None:
            purpose_map = eligibility.get(clean_purpose) or {}
            if clean_prov not in purpose_map:
                raise ValueError(f"Unknown broker provider '{clean_prov}'.")
            entry = purpose_map[clean_prov]
            if not entry.get("usable"):
                raise ValueError(str(entry.get("reason") or f"Provider '{clean_prov}' is not usable for {clean_purpose}."))

        prefs = self._load_broker_preferences()
        prefs[clean_purpose] = clean_prov
        pref_path = self._broker_preferences_path()
        pref_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = pref_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(prefs, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, pref_path)

        updated = self.get_brokers_status_payload()
        updated["updated_purpose"] = clean_purpose
        updated["updated_provider_id"] = clean_prov
        return updated

    def get_broker_data_service(self):
        from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
        from backend.app.brokers.contracts import ProviderId
        from backend.app.brokers.data_service import UnifiedBrokerDataService
        from backend.app.brokers.registry import build_default_broker_registry

        def _snap():
            with self._health_lock:
                return self.health.evaluate(power_status=self.check_clock_and_power())

        return UnifiedBrokerDataService(
            registry=build_default_broker_registry(),
            adapters={
                ProviderId.ANGEL_ONE: AngelOneBrokerAdapter(provider=self.provider, ws_feed=self.ws_feed),
                ProviderId.GROWW: self.groww_adapter,
                ProviderId.ZERODHA: self.zerodha_adapter,
            },
            health_snapshot_provider=_snap,
        )

    def _resolve_indices_for_status(self, snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        data_status = snap.get("data_status", "UNAVAILABLE")
        signals = snap.get("signals") or {}
        in_hours = signals.get("in_trading_hours")
        session_state = signals.get("market_session_state") or "UNKNOWN"
        freshness_state = signals.get("market_data_freshness") or "UNAVAILABLE"
        age_seconds = signals.get("market_data_age_seconds")

        if data_status == "LIVE":
            return self._call_provider_no_reconnect(
                self.provider.get_indices,
                allow_rest_fetch=not self.ws_feed.is_running,
                market_data_status="LIVE",
                market_session_status=session_state,
                freshness_status=freshness_state,
                age_seconds=age_seconds,
            )
        if data_status == "SIMULATED":
            return self.fallback_provider.get_indices()
        has_cached = bool(getattr(self.provider, "cached_quotes", None))
        if getattr(self.provider, "is_authenticated", False) or has_cached:
            if not in_hours:
                pres_status = "LAST_RECEIVED"
            elif data_status == "STALE":
                pres_status = "STALE"
            elif data_status == "REST_SNAPSHOT":
                pres_status = "LAST_RECEIVED"
            else:
                pres_status = "LAST_RECEIVED" if has_cached else "UNAVAILABLE"
            return self._call_provider_no_reconnect(
                self.provider.get_indices,
                allow_rest_fetch=False,
                market_data_status=pres_status,
                market_session_status=session_state,
                freshness_status=freshness_state,
                age_seconds=age_seconds,
            )
        eod_source = self.default_eod_archive_source()
        return self.get_public_nse_eod_service(eod_source).get_latest_index_snapshots()

    def get_scan_payload(self, sentiment: str = "BULLISH", top_n: int = 5) -> Dict[str, Any]:
        stocks, snap = self._active_stock_universe()
        data_status = snap["data_status"]
        indices = self._resolve_indices_for_status(snap)

        if stocks:
            active_prov = self.provider if data_status == "LIVE" else self.fallback_provider
            result = scan_and_shortlist_universe(
                stocks,
                top_n=top_n,
                market_sentiment=sentiment,
                source_provider=active_prov,
            )
            pos_fn = getattr(active_prov, "get_live_positions", None)
            result["live_portfolio"] = self._call_provider_no_reconnect(pos_fn) if pos_fn else {}
            all_watch = []
            for s in stocks:
                c = s["candles"][-1]["close"] if s.get("candles") else s.get("cmp", 0.0)
                chg = s.get("live_change_pct", 0.0)
                step = get_strike_step(c, symbol=s["symbol"])
                atm_s = round(c / step) * step
                atm_label = f"{int(atm_s) if atm_s.is_integer() else atm_s} CE"
                all_watch.append(
                    {
                        "symbol": s["symbol"],
                        "name": s.get("name", s["symbol"]),
                        "category": s.get("category", "F&O"),
                        "cmp": c,
                        "change_pct": chg,
                        "score": s.get("composite_score", 76.5),
                        "swing": "Active Setup",
                        "opt": atm_label,
                        "data_status": data_status,
                    }
                )
            result["all_watchlist_stocks"] = all_watch
            empty_universe_reason: Optional[str] = None
        else:
            result = {
                "market_sentiment": "UNAVAILABLE",
                "top_movers": [],
                "top_swing_setups": [],
                "top_options_setups": [],
                "avoid_or_vetoed": [],
                "live_portfolio": {},
                "all_watchlist_stocks": [],
            }
            delivery_st = (snap.get("signals") or {}).get("market_data_delivery_status")
            in_hours = (snap.get("signals") or {}).get("in_trading_hours")
            auth_st = (snap.get("signals") or {}).get("broker_auth_status")
            if snap["failure_reasons"]:
                empty_universe_reason = snap["failure_reasons"][0]
            elif delivery_st == MarketDataDeliveryState.OUTSIDE_TRADING_HOURS or (
                auth_st == BrokerAuthState.AUTHENTICATED and in_hours is False
            ):
                empty_universe_reason = MarketDataDeliveryState.OUTSIDE_TRADING_HOURS
            elif data_status != "LIVE":
                empty_universe_reason = f"UNIVERSE_SKIPPED_NOT_LIVE:{data_status}"
            else:
                empty_universe_reason = "LIVE_EQUITY_CANDLE_FETCH_EMPTY"

        result["indices"] = indices
        diag_fn = getattr(self.provider, "get_instrument_diagnostics", None)
        inst_diag = diag_fn() if callable(diag_fn) and getattr(self.provider, "is_authenticated", False) else {}
        ws_diag = dict(self.ws_feed.get_diagnostics())
        ws_diag["rest_snapshot_timestamp"] = snap["signals"].get("last_rest_snapshot_timestamp")
        ws_diag["instrument_diagnostics"] = inst_diag
        ws_diag["last_auth_error"] = getattr(self.provider, "last_auth_error", None)
        ws_diag["last_rest_error"] = getattr(self.provider, "last_rest_error", None)

        result["data_source"] = self._describe_data_source(data_status)
        result["data_status"] = data_status
        result["engine_status"] = snap["engine_status"]
        result["failure_reasons"] = snap["failure_reasons"]
        result["warnings"] = list(snap.get("warnings") or [])
        result["signals"] = snap["signals"]
        result["remote_available"] = snap["remote_available"]
        result["empty_universe_reason"] = empty_universe_reason
        live_idx_avail = any(
            str((idx or {}).get("presentation_status") or (idx or {}).get("data_status") or "").upper() == "LIVE"
            for idx in (indices or [])
            if isinstance(idx, dict)
        )
        live_eq_feed_avail = bool(
            data_status == "LIVE"
            and any(
                not meta.get("is_index")
                and (
                    (getattr(self.provider, "cached_quotes", None) or {}).get(sym)
                    or (getattr(self.provider, "cached_quotes", None) or {}).get(f"{sym}-EQ")
                )
                for sym, meta in FNO_TOKEN_MAP.items()
            )
        )
        live_eq_candles_avail = bool(
            data_status == "LIVE"
            and any(bool(s.get("candles")) for s in (stocks or []))
        )
        in_hours_flag = bool((snap.get("signals") or {}).get("in_trading_hours"))
        live_rec_ok = bool(data_status == "LIVE" and in_hours_flag and live_eq_candles_avail)
        if live_rec_ok:
            readiness_label = "LIVE_OPERATIONAL"
            readiness_reason = "NSE regular session active with live WebSocket ticks and equity candles."
        elif live_idx_avail and not live_eq_candles_avail:
            readiness_label = "LIVE INDEX FEED AVAILABLE — EQUITY SCANNER NOT READY"
            rest_err = getattr(self.provider, "last_rest_error", None)
            if isinstance(rest_err, dict) and rest_err.get("category") == "REST_FORBIDDEN":
                readiness_reason = (
                    f"Angel One historical getCandleData returned HTTP {rest_err.get('http_status')} "
                    f"(REST_FORBIDDEN): {rest_err.get('message') or 'endpoint access denied'}."
                )
            else:
                readiness_reason = empty_universe_reason or "Live index ticks active, but live equity candles are unavailable."
        elif data_status == "LIVE" and not in_hours_flag:
            readiness_label = "HISTORICAL_EOD_ONLY"
            readiness_reason = "Outside NSE regular trading hours."
        else:
            readiness_label = "HISTORICAL_EOD_ONLY"
            readiness_reason = empty_universe_reason or "Live broker feed unavailable; use verified Historical EOD."

        result["live_readiness"] = {
            "live_index_feed_available": live_idx_avail,
            "live_equity_feed_available": live_eq_feed_avail,
            "live_equity_candles_available": live_eq_candles_avail,
            "live_recommendations_operational": live_rec_ok,
            "status_label": readiness_label,
            "reason": readiness_reason,
        }
        result["missing_instruments"] = (
            list(inst_diag.get("missing_instruments") or [])
            or (list(inst_diag.get("missing_indices") or []) + list(inst_diag.get("missing_equities") or []))
        )
        result["feed_diagnostics"] = ws_diag
        result["server_time"] = datetime.now(timezone.utc).isoformat()
        return redact_payload(
            result,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_nifty_recommendations_payload(
        self,
        *,
        horizon: str = "ALL",
        archive_source: str = "candidate_34",
        capture_snapshot: bool = False,
    ) -> Dict[str, Any]:
        """Return deterministic, evidence-backed NIFTY 50 Intraday & Swing recommendations."""
        from backend.app.core.market_scanner import _find_benchmark_bars, _load_nse_eod_dataset
        from backend.app.core.trade_recommendations import (
            evaluate_nifty_intraday_recommendation,
            evaluate_nifty_swing_recommendation,
            rank_recommendation_candidates,
            validate_nifty_swing_walkforward,
        )

        hz = str(horizon or "ALL").strip().upper()
        if hz not in ("ALL", "INTRADAY", "SWING"):
            raise ValueError(f"Unsupported horizon '{horizon}'. Expected ALL, INTRADAY, or SWING.")

        svc = self.get_public_nse_eod_service(archive_source)
        ds = _load_nse_eod_dataset(svc.data_root)
        _, b_map = _find_benchmark_bars(ds.get("indices_by_name_date", {}))
        daily_bars = [b_map[d] for d in sorted(b_map.keys())]
        swing_rec = evaluate_nifty_swing_recommendation(
            daily_bars,
            data_freshness="HISTORICAL_EOD" if daily_bars else "UNAVAILABLE",
            source_provenance=f"PUBLIC_NSE_EOD_{archive_source.upper()}",
        )
        walkforward = validate_nifty_swing_walkforward(daily_bars)

        snap = self.health.evaluate()
        in_hours = bool((snap.get("signals") or {}).get("in_trading_hours"))
        data_status = str(snap.get("data_status") or "UNAVAILABLE")
        intraday_freshness = "LIVE" if (in_hours and data_status == "LIVE") else (
            "STALE" if data_status == "STALE" else "UNAVAILABLE"
        )
        ws_path = self.state_dir / "chart_candles" / "ws_intraday_1m_NIFTY_50.json"
        bars_1m: List[Dict[str, Any]] = []
        if ws_path.exists():
            try:
                raw_ws = json.loads(ws_path.read_text(encoding="utf-8"))
                if isinstance(raw_ws, list):
                    bars_1m = raw_ws
                elif isinstance(raw_ws, dict):
                    bars_1m = list(raw_ws.get("candles") or [])
            except Exception:
                bars_1m = []

        from backend.app.data.session_clock import IST_ZONE

        now_ist = datetime.now(IST_ZONE)
        intraday_rec = evaluate_nifty_intraday_recommendation(
            bars_1m,
            higher_tf_regime=swing_rec["market_regime"],
            data_freshness=intraday_freshness,
            in_trading_hours=in_hours,
            source_provenance="WEBSOCKET_V2_LIVE" if intraday_freshness == "LIVE" else "PERSISTED_WS_V2",
            current_session_date=now_ist.date().isoformat(),
            now_ist=now_ist,
        )

        candidates = []
        if hz in ("ALL", "SWING"):
            candidates.append(swing_rec)
        if hz in ("ALL", "INTRADAY"):
            candidates.append(intraday_rec)

        ranked = rank_recommendation_candidates(candidates)
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "instrument": "NIFTY 50",
            "exchange": "NSE",
            "horizon_filter": hz,
            "market_regime": swing_rec["market_regime"],
            "intraday_suitable": bool(in_hours and data_status == "LIVE"),
            "swing_suitable": bool(len(daily_bars) >= 21),
            "actionable_count": ranked["actionable_count"],
            "watch_count": ranked["watch_count"],
            "rejected_count": ranked["rejected_count"],
            "recommendations": ranked["ranked_candidates"],
            "historical_validation": walkforward,
            "order_execution_enabled": False,
            "research_only": True,
        }
        redacted = redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )
        if capture_snapshot:
            from backend.app.core.recommendation_journal import adapt_nifty_recommendations

            snaps = adapt_nifty_recommendations(redacted)
            cap = self.recommendation_journal.capture_batch(source_type="NIFTY", snapshots=snaps)
            redacted["journal_capture"] = cap.to_dict()
        return redacted

    def get_equity_recommendations_payload(
        self,
        *,
        archive_source: str = "candidate_34",
        limit: int = 20,
        min_turnover_cr: float = 1.0,
        include_rejected: bool = True,
        include_walkforward: bool = False,
        capture_snapshot: bool = False,
    ) -> Dict[str, Any]:
        """Return deterministic, evidence-backed NSE equity recommendations from verified EOD data."""
        from backend.app.core.equity_recommendations import evaluate_nse_equity_recommendations

        lim = max(1, min(50, int(limit)))
        min_turn = max(0.0, float(min_turnover_cr))
        svc = self.get_public_nse_eod_service(archive_source)
        payload = evaluate_nse_equity_recommendations(
            svc.data_root,
            archive_source=archive_source,
            limit=lim,
            min_turnover_cr=min_turn,
            include_rejected=include_rejected,
            include_walkforward=include_walkforward,
        )
        redacted = redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )
        if capture_snapshot:
            from backend.app.core.recommendation_journal import adapt_equity_recommendations

            snaps = adapt_equity_recommendations(redacted)
            cap = self.recommendation_journal.capture_batch(source_type="EQUITIES", snapshots=snaps)
            redacted["journal_capture"] = cap.to_dict()
        return redacted

    def capture_recommendation_snapshots(
        self,
        *,
        archive_source: str = "candidate_34",
        include_scan_vetoes: bool = True,
        generation_event_id: Optional[str] = None,
        event_source: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Explicit recommendation generation + immutable snapshot capture event."""
        from backend.app.core.recommendation_journal import (
            adapt_equity_recommendations,
            adapt_nifty_recommendations,
            adapt_scan_veto_records,
            build_capture_coverage_accounting,
        )

        nifty_payload = self.get_nifty_recommendations_payload(
            horizon="ALL",
            archive_source=archive_source,
            capture_snapshot=False,
        )
        equity_payload = self.get_equity_recommendations_payload(
            archive_source=archive_source,
            limit=None,
            include_rejected=True,
            include_walkforward=False,
        )
        scan_payload = self.get_scan_payload() if include_scan_vetoes else None
        all_snaps = []
        all_snaps.extend(adapt_nifty_recommendations(nifty_payload))
        all_snaps.extend(adapt_equity_recommendations(equity_payload))
        if scan_payload is not None:
            all_snaps.extend(adapt_scan_veto_records(scan_payload))

        cat_cov = build_capture_coverage_accounting(
            nifty_payload=nifty_payload,
            equity_payload=equity_payload,
            scan_payload=scan_payload,
        )
        cap = self.recommendation_journal.capture_batch(
            source_type="COMBINED",
            snapshots=all_snaps,
            generation_event_id=generation_event_id,
            event_source=event_source or "EXPLICIT_GENERATION",
            category_coverage=cat_cov,
        )
        return cap.to_dict()

    def get_opportunity_lifecycle_payload(
        self,
        *,
        archive_source: str = "candidate_34",
        symbol: Optional[str] = None,
        state: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
        min_turnover_cr: float = 1.0,
    ) -> Dict[str, Any]:
        """Return deterministic Trade Opportunity Lifecycle Intelligence from verified EOD data."""
        from backend.app.core.opportunity_lifecycle import evaluate_opportunity_lifecycle

        lim = max(1, min(50, int(limit)))
        off = max(0, int(offset))
        min_turn = max(0.0, float(min_turnover_cr))
        snap = self.health.evaluate()
        in_hours = bool((snap.get("signals") or {}).get("in_trading_hours"))
        data_status = str(snap.get("data_status") or "UNAVAILABLE")
        intraday_freshness = "LIVE" if (in_hours and data_status == "LIVE") else (
            "STALE" if data_status == "STALE" else "UNAVAILABLE"
        )
        svc = self.get_public_nse_eod_service(archive_source)
        payload = evaluate_opportunity_lifecycle(
            svc.data_root,
            archive_source=archive_source,
            symbol=symbol,
            state=state,
            limit=lim,
            offset=off,
            min_turnover_cr=min_turn,
            intraday_state_dir=self.state_dir,
            intraday_freshness=intraday_freshness,
            in_trading_hours=in_hours,
            intraday_provenance="WEBSOCKET_V2_LIVE" if intraday_freshness == "LIVE" else "UNAVAILABLE",
        )
        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_scanner_status_payload(self) -> Dict[str, Any]:
        from backend.app.core.market_scanner import inspect_local_scanner_data_status

        with self._health_lock:
            snap = self.health.evaluate(power_status=self.power_monitor.get_status())
        status = inspect_local_scanner_data_status(
            environ=self.environ,
            repo_root=REPO_ROOT,
            health_snapshot=snap,
        )
        status["requires_broker_auth_for_eod"] = False
        status["order_execution_enabled"] = False
        status["active_live_feed"] = {
            "data_status": snap.get("data_status"),
            "engine_status": snap.get("engine_status"),
            "broker_auth_status": (snap.get("signals") or {}).get("broker_auth_status"),
        }
        return redact_payload(
            status,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_scanner_opportunities_payload(
        self,
        *,
        source: str = "nse_eod",
        archive_source: Optional[str] = None,
        session_date: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        search: Optional[str] = None,
        include_rejected: bool = False,
        min_turnover_cr: float = 1.0,
    ) -> Dict[str, Any]:
        from backend.app.core.market_intelligence import ARCHIVE_SOURCES
        from backend.app.core.market_scanner import (
            scan_angel_one_live_opportunities,
            scan_public_nse_eod,
        )

        src = (source or "nse_eod").strip().lower()
        if src == "nse_eod":
            resolved_archive = (archive_source or "").strip() or self.default_eod_archive_source()
            if resolved_archive not in ARCHIVE_SOURCES:
                raise ValueError(f"Unsupported archive_source '{resolved_archive}'.")
            payload = scan_public_nse_eod(
                environ=self.environ,
                archive_subdir=ARCHIVE_SOURCES[resolved_archive],
                session_date=session_date,
                limit=limit,
                offset=offset,
                search=search,
                include_rejected=include_rejected,
                min_turnover_cr=min_turnover_cr,
            )
            payload["archive_source"] = resolved_archive
        elif src == "angel_live":
            with self._health_lock:
                snap = self.health.evaluate(power_status=self.power_monitor.get_status())
            if snap.get("data_status") != DataStatus.LIVE:
                payload = scan_angel_one_live_opportunities(
                    stocks=(),
                    indices=(),
                    health_snapshot=snap,
                    source_provider=self.provider,
                    limit=limit,
                    offset=offset,
                    search=search,
                    include_rejected=include_rejected,
                    min_turnover_cr=min_turnover_cr,
                )
            else:
                stocks, live_snap = self._active_stock_universe()
                indices = self._resolve_indices_for_status(live_snap)
                payload = scan_angel_one_live_opportunities(
                    stocks=stocks,
                    indices=indices,
                    health_snapshot=live_snap,
                    source_provider=self.provider,
                    limit=limit,
                    offset=offset,
                    search=search,
                    include_rejected=include_rejected,
                    min_turnover_cr=min_turnover_cr,
                )
        else:
            raise ValueError(f"Unsupported scanner source '{source}'; expected 'nse_eod' or 'angel_live'.")

        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_equity_recommendations_payload(
        self,
        *,
        archive_source: str = "candidate_34",
        limit: Optional[int] = 20,
        min_turnover_cr: float = 1.0,
        include_rejected: bool = True,
        include_walkforward: bool = False,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return deterministic, evidence-backed NSE equity recommendations from verified EOD data."""
        from backend.app.core.equity_recommendations import evaluate_nse_equity_recommendations

        lim = None if limit is None else max(1, min(50, int(limit)))
        min_turn = max(0.0, float(min_turnover_cr))
        norm_search = None if search is None else (str(search).strip() or None)
        if norm_search is not None and len(norm_search) > 64:
            raise ValueError("search query must be at most 64 characters")
        svc = self.get_public_nse_eod_service(archive_source)
        payload = evaluate_nse_equity_recommendations(
            svc.data_root,
            archive_source=archive_source,
            limit=lim,
            min_turnover_cr=min_turn,
            include_rejected=include_rejected,
            include_walkforward=include_walkforward,
            search=norm_search,
        )
        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_broker_data_service(self):
        from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
        from backend.app.brokers.contracts import ProviderId
        from backend.app.brokers.data_service import UnifiedBrokerDataService
        from backend.app.brokers.registry import build_default_broker_registry

        def _snap():
            with self._health_lock:
                return self.health.evaluate(power_status=self.check_clock_and_power())

        return UnifiedBrokerDataService(
            registry=build_default_broker_registry(),
            adapters={
                ProviderId.ANGEL_ONE: AngelOneBrokerAdapter(provider=self.provider, ws_feed=self.ws_feed),
                ProviderId.GROWW: self.groww_adapter,
                ProviderId.ZERODHA: self.zerodha_adapter,
            },
            health_snapshot_provider=_snap,
        )

    def get_scanner_walkforward_payload(
        self,
        *,
        holding_sessions: int = 5,
        round_trip_cost_bps: float = 20.0,
        min_turnover_cr: float = 1.0,
    ) -> Dict[str, Any]:
        from backend.app.core.market_scanner import (
            _load_nse_eod_dataset,
            inspect_local_scanner_data_status,
            run_scanner_walkforward_evaluation,
        )
        from backend.app.runtime.research_exports import resolve_research_data_root

        root = resolve_research_data_root(self.environ)
        loaded = _load_nse_eod_dataset(root)
        if not loaded["session_dates"] or not loaded["bars_by_isin_date"]:
            st = inspect_local_scanner_data_status(data_root=root, environ=self.environ)
            payload = {
                "status": "UNAVAILABLE",
                "reason": "NO_VERIFIED_NSE_EOD_DATASET_ON_DISK",
                "missing_requirements": st["missing_requirements"],
                "resolved_trades": 0,
            }
        else:
            payload = run_scanner_walkforward_evaluation(
                session_dates=loaded["session_dates"],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
                delivery_records=loaded["delivery_records"],
                holding_sessions=holding_sessions,
                round_trip_cost_bps=round_trip_cost_bps,
                min_turnover_cr=min_turnover_cr,
            )
        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_equity_recommendations_payload(
        self,
        *,
        archive_source: str = "candidate_34",
        limit: Optional[int] = 20,
        min_turnover_cr: float = 1.0,
        include_rejected: bool = True,
        include_walkforward: bool = False,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return deterministic, evidence-backed NSE equity recommendations from verified EOD data."""
        from backend.app.core.equity_recommendations import evaluate_nse_equity_recommendations

        lim = None if limit is None else max(1, min(50, int(limit)))
        min_turn = max(0.0, float(min_turnover_cr))
        norm_search = None if search is None else (str(search).strip() or None)
        if norm_search is not None and len(norm_search) > 64:
            raise ValueError("search query must be at most 64 characters")
        svc = self.get_public_nse_eod_service(archive_source)
        payload = evaluate_nse_equity_recommendations(
            svc.data_root,
            archive_source=archive_source,
            limit=lim,
            min_turnover_cr=min_turn,
            include_rejected=include_rejected,
            include_walkforward=include_walkforward,
            search=norm_search,
        )
        return redact_payload(
            payload,
            extra_secrets=self._collect_all_secrets(),
            environ=self.environ,
        )

    def get_broker_data_service(self):
        from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
        from backend.app.brokers.contracts import ProviderId
        from backend.app.brokers.data_service import UnifiedBrokerDataService
        from backend.app.brokers.registry import build_default_broker_registry

        def _snap():
            with self._health_lock:
                return self.health.evaluate(power_status=self.check_clock_and_power())

        return UnifiedBrokerDataService(
            registry=build_default_broker_registry(),
            adapters={
                ProviderId.ANGEL_ONE: AngelOneBrokerAdapter(provider=self.provider, ws_feed=self.ws_feed),
                ProviderId.GROWW: self.groww_adapter,
                ProviderId.ZERODHA: self.zerodha_adapter,
            },
            health_snapshot_provider=_snap,
        )

    def request_owner_shutdown(self, reason: str = "OWNER_API_SHUTDOWN") -> Dict[str, Any]:
        self.ws_feed.stop(reason=reason, wait=False)
        try:
            self.chart_service.flush_all()
        except Exception:
            pass
        with self._health_lock:
            self.health.owner_shutdown_requested = True
            self.power_monitor.mark_clean_shutdown(reason=reason)
            TradeLensSupervisor.request_owner_shutdown(self.state_dir, reason=reason)
            httpd = self.httpd
        if httpd is not None:
            threading.Thread(target=httpd.shutdown, daemon=True).start()
        return {
            "status": "SHUTTING_DOWN",
            "owner_shutdown": True,
            "reason": reason,
        }


def make_api_handler(runtime: TradeLensAppRuntime) -> type[BaseHTTPRequestHandler]:
    class TradeLensAPIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            raw_msg = format % args if args else format
            safe_msg = redact_url_query_secrets(
                redact_runtime_text(
                    raw_msg,
                    extra_secrets=runtime._collect_all_secrets(),
                    environ=runtime.environ,
                )
            )
            runtime.logger.info("%s - %s", self.client_address[0], safe_msg)

        def _send_headers_list(self, hdrs: List[Tuple[str, str]]) -> None:
            for k, v in hdrs:
                self.send_header(k, v)

        def _send_json(
            self,
            status: int,
            payload: Dict[str, Any],
            allowed_origin: Optional[str] = None,
            preserve_fields: Tuple[str, ...] = (),
        ) -> None:
            safe_payload = redact_payload(
                payload,
                extra_secrets=runtime.remote_access.active_ephemeral_secrets(),
                environ=runtime.environ,
            )
            for field in preserve_fields:
                if field in payload and payload[field] is not None:
                    safe_payload[field] = payload[field]
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self._send_headers_list(
                build_security_headers(allowed_origin=allowed_origin, is_html=False)
            )
            self.end_headers()
            self.wfile.write(json.dumps(safe_payload, indent=2).encode("utf-8"))

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str,
            filename: Optional[str] = None,
            allowed_origin: Optional[str] = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if filename:
                safe_name = filename.replace('"', "")
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
            self._send_headers_list(
                build_security_headers(allowed_origin=allowed_origin, is_html=False)
            )
            self.end_headers()
            self.wfile.write(data)

        def _authorize(self, path: str, method: str, query: str = "") -> Optional[Any]:
            client_ip = self.client_address[0]
            # Allow internal local supervisor probe on /api/health when supervisor & backend share ephemeral secret
            probe_secret = runtime.environ.get("TRADELENS_SUPERVISOR_PROBE_SECRET")
            supplied_probe = self.headers.get("X-TradeLens-Supervisor-Probe")
            if (
                probe_secret
                and supplied_probe
                and path == "/api/health"
                and method == "GET"
                and not query
                and len(probe_secret) >= 12
                and is_allowed_remote_client_ip(client_ip, runtime.remote_access.allowed_vpn_cidrs)[0]
                and hmac.compare_digest(supplied_probe, probe_secret)
            ):
                from backend.app.runtime.security import AuthorizationDecision
                return AuthorizationDecision(
                    allowed=True,
                    reason_code="SUPERVISOR_HEALTH_PROBE",
                    message="Internal supervisor probe.",
                    status_code=200,
                    client_ip=client_ip,
                    is_loopback=True,
                )

            headers = {k: v for k, v in self.headers.items()}
            decision = runtime.remote_access.authorize_request(
                path=path,
                method=method,
                client_ip=client_ip,
                headers=headers,
                query=query,
                require_host_header=True,
            )
            if not decision.allowed:
                if path.startswith("/api/admin/"):
                    runtime.research_exports.record_audit(
                        admin_principal=decision.device_id or f"ip:{client_ip}",
                        action_type=f"{method}:{path}",
                        report_id="N/A",
                        export_format="N/A",
                        result="DENIED",
                        reason_code=decision.reason_code,
                    )
                self._send_json(
                    decision.status_code,
                    {
                        "error": decision.message,
                        "reason_code": decision.reason_code,
                        "remote_available": False,
                        "storage_policy": "MEMORY_ONLY",
                    },
                    allowed_origin=decision.allowed_origin,
                )
                return None
            return decision

        def do_OPTIONS(self) -> None:
            parsed = urlparse(self.path)
            dec = self._authorize(parsed.path, "OPTIONS", query=parsed.query)
            if dec is None:
                return
            self._send_json(200, {"status": "ok"}, allowed_origin=dec.allowed_origin)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            dec = self._authorize(path, "GET", query=parsed.query)
            if dec is None:
                return

            if path in {"/", "/index.html"}:
                html_path = REPO_ROOT / "frontend" / "index.html"
                if html_path.exists():
                    _, hostname = _extract_hostname_without_port(self.headers.get("Host", "127.0.0.1"))
                    fmt_host = f"[{hostname}]" if ":" in hostname else (hostname or "127.0.0.1")
                    rendered, html_headers = render_hardened_html(
                        html_path.read_bytes(),
                        connect_origins=(
                            f"http://{fmt_host}:{self.server.server_port}",
                            f"https://{fmt_host}:{self.server.server_port}",
                        ),
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self._send_headers_list(html_headers)
                    self.end_headers()
                    self.wfile.write(rendered)
                    return
                self._send_json(404, {"error": "Dashboard HTML not found"}, allowed_origin=dec.allowed_origin)
                return

            if path in {"/api/health", "/api/runtime/status"}:
                self._send_json(200, runtime.get_health_payload(), allowed_origin=dec.allowed_origin)
                return

            if path == "/api/brokers/status":
                self._send_json(200, runtime.get_brokers_status_payload(), allowed_origin=dec.allowed_origin)
                return

            if path == "/api/brokers/symbol-coverage":
                raw_syms = query.get("symbols", [""])[0]
                exchange = (query.get("exchange", ["NSE"])[0] or "NSE").strip().upper()
                symbols = [s.strip().upper() for s in str(raw_syms).split(",") if s.strip()]
                if not symbols:
                    symbols = ["NIFTY 50", "BANKNIFTY", "RELIANCE", "TCS", "INFY"]
                if len(symbols) > 50:
                    self._send_json(
                        400,
                        {"error": "Maximum 50 symbols per symbol-coverage request."},
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                if exchange not in {"NSE", "BSE", "NFO"}:
                    self._send_json(
                        400,
                        {"error": f"Invalid exchange '{exchange}'. Allowed: NSE, BSE, NFO."},
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                cov_payload = runtime.get_symbol_coverage_payload(symbols=symbols, exchange=exchange)
                self._send_json(200, cov_payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/brokers/subscriptions":
                sub_payload = runtime.get_symbol_subscriptions_payload()
                self._send_json(200, sub_payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/candles/coverage":
                tf = query.get("timeframe", ["ONE_DAY"])[0]
                strat = query.get("strategy", [None])[0]
                req_raw = query.get("required_candles", [None])[0]
                req_cnt: Optional[int] = None
                if req_raw not in (None, ""):
                    try:
                        req_cnt = int(req_raw)
                        if req_cnt < 1 or req_cnt > 1000:
                            raise ValueError("required_candles out of range")
                    except ValueError:
                        self._send_json(
                            400,
                            {"error": "Invalid required_candles parameter (must be integer 1..1000)."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                try:
                    payload = runtime.get_candle_coverage_payload(
                        timeframe=tf,
                        strategy=strat,
                        required_candle_count=req_cnt,
                    )
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/brokers/zerodha/callback":
                if any(len(query.get(k, [])) > 1 for k in ("request_token", "state", "status", "action")):
                    self._send_json(
                        400,
                        {
                            "status": "INVALID_REQUEST",
                            "authenticated": False,
                            "reason": "Duplicated Zerodha callback parameters rejected.",
                        },
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                cb_res = runtime.zerodha_adapter.handle_callback(
                    request_token=query.get("request_token", [None])[0],
                    state=query.get("state", [None])[0],
                    status=query.get("status", [None])[0],
                    action=query.get("action", [None])[0],
                )
                cb_status = cb_res.get("status")
                http_code = 200 if cb_status == "SUCCESS" else (403 if cb_status == "FORBIDDEN" else 400)
                redacted = redact_payload(
                    cb_res,
                    extra_secrets=runtime._collect_all_secrets(),
                    environ=runtime.environ,
                )
                self._send_json(http_code, redacted, allowed_origin=dec.allowed_origin)
                return

            if path.startswith("/api/brokers/"):
                from backend.app.brokers.registry import UnknownProviderError

                parts = [p for p in path.split("/") if p]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "brokers":
                    _, _, prov_id, op = parts
                    svc = runtime.get_broker_data_service()
                    try:
                        if op == "quote":
                            payload = svc.get_quote(
                                prov_id,
                                symbol=query.get("symbol", [""])[0],
                                exchange=query.get("exchange", [""])[0],
                                segment=query.get("segment", [""])[0],
                                token=query.get("token", [None])[0],
                            )
                        elif op == "positions":
                            seg_vals = query.get("segment")
                            if seg_vals and len(seg_vals) > 1:
                                raise ValueError("Multiple segment parameters are not allowed.")
                            payload = svc.get_positions(prov_id, segment=(seg_vals[0] if seg_vals else None))
                        elif op == "holdings":
                            payload = svc.get_holdings(prov_id)
                        else:
                            self._send_json(404, {"error": f"Unknown broker operation: {op}"}, allowed_origin=dec.allowed_origin)
                            return
                    except UnknownProviderError as exc:
                        self._send_json(404, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                        return
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                        return
                    redacted = redact_payload(
                        payload,
                        extra_secrets=runtime._collect_all_secrets(),
                        environ=runtime.environ,
                    )
                    self._send_json(200, redacted, allowed_origin=dec.allowed_origin)
                    return

            if path == "/api/scan":
                sentiment = query.get("sentiment", ["BULLISH"])[0]
                try:
                    top_n = max(1, min(25, int(query.get("top_n", ["5"])[0])))
                except ValueError:
                    top_n = 5
                self._send_json(200, runtime.get_scan_payload(sentiment=sentiment, top_n=top_n), allowed_origin=dec.allowed_origin)
                return

            if path == "/api/positions":
                snap = runtime.health.evaluate(power_status=runtime.check_clock_and_power())
                if snap["data_status"] == "LIVE":
                    pos_fn = getattr(runtime.provider, "get_live_positions", None)
                    live_pos = runtime._call_provider_no_reconnect(pos_fn) if pos_fn else {}
                else:
                    live_pos = {
                        "positions": [],
                        "total_pnl": 0.0,
                        "realised_pnl": 0.0,
                        "unrealised_pnl": 0.0,
                        "has_live_positions": False,
                        "data_status": snap["data_status"],
                        "failure_reasons": snap["failure_reasons"],
                    }
                self._send_json(200, live_pos, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/indices":
                _, snap = runtime._active_stock_universe()
                indices = runtime._resolve_indices_for_status(snap)
                eod_source = runtime.default_eod_archive_source()
                eod_svc = runtime.get_public_nse_eod_service(eod_source)
                sync_state_path = runtime.state_dir / "eod_sync_status.json"
                eod_sync = eod_svc.get_sync_status(archive_source=eod_source, sync_state_path=sync_state_path)
                eod_snapshot_status = "UNAVAILABLE"
                eod_session_date = eod_sync.get("last_imported_session_date")
                if not indices:
                    indices = eod_svc.get_latest_index_snapshots()
                if any(item.get("presentation_status") == "HISTORICAL_EOD" for item in indices):
                    eod_snapshot_status = "HISTORICAL_EOD"
                elif any(item.get("presentation_status") == "STALE" for item in indices):
                    eod_snapshot_status = "STALE"
                diag_fn = getattr(runtime.provider, "get_instrument_diagnostics", None)
                inst_diag = diag_fn() if callable(diag_fn) and getattr(runtime.provider, "is_authenticated", False) else {}
                ws_diag = dict(runtime.ws_feed.get_diagnostics())
                ws_diag["rest_snapshot_timestamp"] = snap["signals"].get("last_rest_snapshot_timestamp")
                ws_diag["instrument_diagnostics"] = inst_diag
                payload = redact_payload(
                    {
                        "indices": indices,
                        "data_status": snap["data_status"],
                        "live_feed_status": snap["data_status"],
                        "eod_snapshot_status": eod_snapshot_status,
                        "eod_session_date": eod_session_date,
                        "eod_archive_source": eod_source,
                        "eod_sync_status": eod_sync,
                        "engine_status": snap["engine_status"],
                        "failure_reasons": snap["failure_reasons"],
                        "signals": snap["signals"],
                        "missing_instruments": (
                            list(inst_diag.get("missing_instruments") or [])
                            or (list(inst_diag.get("missing_indices") or []) + list(inst_diag.get("missing_equities") or []))
                        ),
                        "feed_diagnostics": ws_diag,
                    },
                    extra_secrets=runtime._collect_all_secrets(),
                    environ=runtime.environ,
                )
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path.startswith("/api/stock/"):
                symbol = path.split("/api/stock/", 1)[1].strip().upper()
                stocks, snap = runtime._active_stock_universe()
                target = next((s for s in stocks if s["symbol"] == symbol), None)
                if target:
                    active_prov = runtime.provider if snap["data_status"] == "LIVE" else runtime.fallback_provider
                    profile = evaluate_single_stock_full_profile(target, source_provider=active_prov)
                    profile["data_status"] = snap["data_status"]
                    profile["engine_status"] = snap["engine_status"]
                    self._send_json(200, profile, allowed_origin=dec.allowed_origin)
                else:
                    self._send_json(
                        404 if snap["data_status"] in {"LIVE", "SIMULATED"} else 503,
                        {
                            "error": f"Symbol '{symbol}' unavailable.",
                            "data_status": snap["data_status"],
                            "failure_reasons": snap["failure_reasons"],
                        },
                        allowed_origin=dec.allowed_origin,
                    )
                return

            if path == "/api/ledger":
                self._send_json(200, runtime.ledger.get_summary(), allowed_origin=dec.allowed_origin)
                return

            if path == "/api/remote/devices":
                status_f = query.get("status", [None])[0]
                self._send_json(
                    200,
                    {
                        "devices": runtime.remote_access.list_devices(status_filter=status_f),
                        "connectivity": runtime.remote_access.summarize_connectivity(),
                    },
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/setup/state":
                setup_state = runtime.stage_b_setup.get_setup_state(
                    persist=False,
                    is_remote_view=not dec.is_loopback,
                    remote_device_id=dec.device_id,
                )
                self._send_json(200, setup_state, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/public-eod/status":
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                raw_source = (query.get("source", ["original_10"])[0] or "original_10").strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(400, {"error": "Invalid 'source' query parameter."}, allowed_origin=dec.allowed_origin)
                    return
                payload = runtime.get_public_nse_eod_service(raw_source).get_status()
                payload["archive_source"] = raw_source
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/public-eod/sync-status":
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                default_src = runtime.default_eod_archive_source()
                raw_source = (query.get("source", [default_src])[0] or default_src).strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(400, {"error": "Invalid 'source' query parameter."}, allowed_origin=dec.allowed_origin)
                    return
                payload = runtime.get_public_nse_eod_service(raw_source).get_sync_status(
                    archive_source=raw_source,
                    sync_state_path=runtime.state_dir / "eod_sync_status.json",
                )
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/personal-watchlist":
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                raw_source = (query.get("source", ["original_10"])[0] or "original_10").strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(
                        400,
                        {"error": "Invalid 'source' query parameter; expected 'original_10', 'candidate_30', or 'candidate_32'."},
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                raw_date = (query.get("date", [None])[0] or "").strip() or None
                if raw_date is not None:
                    try:
                        from datetime import date as _dt_date
                        _dt_date.fromisoformat(raw_date)
                    except ValueError:
                        self._send_json(
                            400,
                            {"error": "Invalid 'date' query parameter; expected YYYY-MM-DD."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                self._send_json(
                    200,
                    runtime.get_personal_watchlist_view(archive_source=raw_source, session_date=raw_date),
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/public-eod/instruments":
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                raw_source = (query.get("source", ["original_10"])[0] or "original_10").strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(400, {"error": "Invalid 'source' query parameter."}, allowed_origin=dec.allowed_origin)
                    return
                payload = runtime.get_public_nse_eod_service(raw_source).list_instruments()
                payload["archive_source"] = raw_source
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/public-eod/chart":
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                raw_source = (query.get("source", ["original_10"])[0] or "original_10").strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(400, {"error": "Invalid 'source' query parameter."}, allowed_origin=dec.allowed_origin)
                    return
                sym = query.get("symbol", ["Nifty 50"])[0]
                try:
                    lim = max(1, min(500, int(query.get("limit", ["60"])[0])))
                except ValueError:
                    lim = 60
                payload = runtime.get_public_nse_eod_service(raw_source).get_daily_chart(symbol=sym, limit=lim)
                payload["archive_source"] = raw_source
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/public-eod/watchlist":
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                raw_source = (query.get("source", ["original_10"])[0] or "original_10").strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(400, {"error": "Invalid 'source' query parameter."}, allowed_origin=dec.allowed_origin)
                    return
                s_date = query.get("date", [None])[0]
                search_q = query.get("search", [None])[0]
                try:
                    lim = max(1, min(250, int(query.get("limit", ["50"])[0])))
                except ValueError:
                    lim = 50
                raw_offset = query.get("offset", [None])[0]
                if raw_offset is None:
                    offset_val = 0
                else:
                    try:
                        offset_val = int(raw_offset)
                    except ValueError:
                        self._send_json(
                            400,
                            {"error": "Invalid 'offset' query parameter; must be a non-negative integer."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                    if offset_val < 0:
                        self._send_json(
                            400,
                            {"error": "Invalid 'offset' query parameter; must be a non-negative integer."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                payload = runtime.get_public_nse_eod_service(raw_source).get_watchlist(
                    session_date=s_date,
                    limit=lim,
                    offset=offset_val,
                    search=search_q,
                )
                payload["archive_source"] = raw_source
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/public-eod/intelligence":
                raw_date = (query.get("date", [None])[0] or "").strip() or None
                if raw_date is not None:
                    try:
                        from datetime import date as _dt_date
                        _dt_date.fromisoformat(raw_date)
                    except ValueError:
                        self._send_json(
                            400,
                            {"error": "Invalid 'date' query parameter; expected YYYY-MM-DD."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                raw_lim = query.get("limit", [None])[0]
                if raw_lim is None:
                    lim_val = 25
                else:
                    try:
                        lim_val = int(raw_lim)
                    except ValueError:
                        self._send_json(
                            400,
                            {"error": "Invalid 'limit' query parameter; must be an integer between 1 and 100."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                    if lim_val < 1:
                        self._send_json(
                            400,
                            {"error": "Invalid 'limit' query parameter; must be an integer between 1 and 100."},
                            allowed_origin=dec.allowed_origin,
                        )
                        return
                    lim_val = min(100, lim_val)
                min_turn_raw = query.get("min_turnover", [None])[0]
                min_vol_raw = query.get("min_volume", [None])[0]
                extra_kwargs: Dict[str, Any] = {}
                if min_turn_raw is not None:
                    try:
                        extra_kwargs["min_turnover_inr"] = max(0.0, float(min_turn_raw))
                    except ValueError:
                        self._send_json(400, {"error": "Invalid 'min_turnover' query parameter."}, allowed_origin=dec.allowed_origin)
                        return
                if min_vol_raw is not None:
                    try:
                        extra_kwargs["min_volume_shares"] = max(0, int(min_vol_raw))
                    except ValueError:
                        self._send_json(400, {"error": "Invalid 'min_volume' query parameter."}, allowed_origin=dec.allowed_origin)
                        return
                from backend.app.core.market_intelligence import ARCHIVE_SOURCES
                raw_source = (query.get("source", ["original_10"])[0] or "original_10").strip()
                if raw_source not in ARCHIVE_SOURCES:
                    self._send_json(
                        400,
                        {"error": "Invalid 'source' query parameter; expected 'original_10', 'candidate_30', or 'candidate_32'."},
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                mi_service = runtime.get_market_intelligence_service(raw_source)
                report_payload = mi_service.generate_report(
                    session_date=raw_date,
                    limit=lim_val,
                    **extra_kwargs,
                )
                eod_svc = runtime.get_public_nse_eod_service(raw_source)
                report_payload["market_movers"] = eod_svc.get_market_movers(
                    session_date=report_payload.get("session_date"),
                )
                report_payload["sector_indices"] = eod_svc.get_latest_index_snapshots(
                    symbols=eod_svc.SECTOR_TERMINAL_INDICES,
                )
                self._send_json(
                    200,
                    report_payload,
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/scanner/status":
                self._send_json(
                    200,
                    runtime.get_scanner_status_payload(),
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/scanner/opportunities":
                src = query.get("source", ["nse_eod"])[0]
                arch_src = query.get("archive_source", [None])[0]
                s_date = query.get("date", [None])[0]
                search_q = query.get("search", [None])[0]
                include_rej = query.get("include_rejected", ["0"])[0] == "1"
                try:
                    lim = max(1, min(250, int(query.get("limit", ["50"])[0])))
                    offset_val = int(query.get("offset", ["0"])[0])
                    min_turn = float(query.get("min_turnover_cr", ["1.0"])[0])
                    if offset_val < 0 or min_turn < 0:
                        raise ValueError("offset and min_turnover_cr must be non-negative")
                except ValueError:
                    self._send_json(
                        400,
                        {"error": "Invalid scanner numeric query parameter (limit/offset/min_turnover_cr)."},
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                try:
                    payload = runtime.get_scanner_opportunities_payload(
                        source=src,
                        archive_source=arch_src,
                        session_date=s_date,
                        limit=lim,
                        offset=offset_val,
                        search=search_q,
                        include_rejected=include_rej,
                        min_turnover_cr=min_turn,
                    )
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/scanner/walkforward":
                try:
                    hold_days = max(1, min(30, int(query.get("holding_sessions", ["5"])[0])))
                    cost_bps = max(0.0, min(500.0, float(query.get("round_trip_cost_bps", ["20.0"])[0])))
                    min_turn = max(0.0, float(query.get("min_turnover_cr", ["1.0"])[0]))
                except ValueError:
                    self._send_json(
                        400,
                        {"error": "Invalid walk-forward query parameter."},
                        allowed_origin=dec.allowed_origin,
                    )
                    return
                self._send_json(
                    200,
                    runtime.get_scanner_walkforward_payload(
                        holding_sessions=hold_days,
                        round_trip_cost_bps=cost_bps,
                        min_turnover_cr=min_turn,
                    ),
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/recommendations/nifty":
                horizon = query.get("horizon", ["ALL"])[0]
                archive = query.get("archive", ["candidate_34"])[0]
                try:
                    payload = runtime.get_nifty_recommendations_payload(
                        horizon=horizon,
                        archive_source=archive,
                    )
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/recommendations/equities":
                archive = query.get("archive", ["candidate_34"])[0]
                try:
                    lim = int(query.get("limit", ["12"])[0])
                    if lim < 1 or lim > 50:
                        raise ValueError("limit must be between 1 and 50")
                    min_turn = float(query.get("min_turnover_cr", ["1.0"])[0])
                    inc_wf = query.get("include_walkforward", ["0"])[0] in ("1", "true", "yes")
                    raw_search = query.get("search", [None])[0]
                    search_q = None if raw_search is None else (raw_search.strip() or None)
                    if search_q is not None and len(search_q) > 64:
                        raise ValueError("search query must be at most 64 characters")
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                try:
                    payload = runtime.get_equity_recommendations_payload(
                        archive_source=archive,
                        limit=lim,
                        min_turnover_cr=min_turn,
                        include_rejected=True,
                        include_walkforward=inc_wf,
                        search=search_q,
                    )
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/recommendations/journal/coverage":
                cov = runtime.recommendation_journal.get_coverage_report(state_dir=runtime.state_dir)
                self._send_json(200, cov, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/recommendations/outcomes/coverage":
                bid = (query.get("batch_id", [None])[0] or "").strip() or None
                arch = (query.get("archive_source", ["candidate_34"])[0] or "candidate_34").strip()
                cov = runtime.recommendation_journal.get_outcome_coverage(
                    batch_id=bid,
                    data_root=runtime.public_nse_eod.data_root,
                    archive_source=arch,
                )
                self._send_json(200, cov, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/recommendations/outcomes":
                bid = (query.get("batch_id", [None])[0] or "").strip() or None
                rec_id = (query.get("recommendation_id", [None])[0] or "").strip() or None
                hz_filter = (query.get("horizon", [None])[0] or "").strip().upper() or None
                elig_filter = (query.get("eligibility_status", [None])[0] or "").strip().upper() or None
                dec_filter = (query.get("decision", [None])[0] or "").strip().upper() or None
                latest_only = str(query.get("latest_revision_only", ["0"])[0]).strip().lower() in {"1", "true", "yes"}
                try:
                    lim = int(query.get("limit", ["50"])[0])
                    off = int(query.get("offset", ["0"])[0])
                    if lim < 1 or lim > 100 or off < 0:
                        raise ValueError("limit must be 1-100 and offset >= 0")
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                res = runtime.recommendation_journal.query_outcomes(
                    batch_id=bid,
                    recommendation_id=rec_id,
                    horizon=hz_filter,
                    eligibility_status=elig_filter,
                    decision=dec_filter,
                    latest_revision_only=latest_only,
                    limit=lim,
                    offset=off,
                )
                self._send_json(200, res, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/recommendations/journal":
                rec_id = (query.get("recommendation_id", [None])[0] or "").strip() or None
                sym = (query.get("symbol", [None])[0] or "").strip().upper() or None
                dec_filter = (query.get("decision", [None])[0] or "").strip().upper() or None
                hz_filter = (query.get("horizon", [None])[0] or "").strip().upper() or None
                d_from = (query.get("date_from", [None])[0] or "").strip() or None
                d_to = (query.get("date_to", [None])[0] or "").strip() or None
                try:
                    lim = int(query.get("limit", ["50"])[0])
                    off = int(query.get("offset", ["0"])[0])
                    if lim < 1 or lim > 100 or off < 0:
                        raise ValueError("limit must be 1-100 and offset >= 0")
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                res = runtime.recommendation_journal.query_snapshots(
                    recommendation_id=rec_id,
                    symbol=sym,
                    decision=dec_filter,
                    horizon=hz_filter,
                    date_from=d_from,
                    date_to=d_to,
                    limit=lim,
                    offset=off,
                )
                self._send_json(200, res, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/opportunities/lifecycle":
                archive = query.get("archive", ["candidate_34"])[0]
                raw_symbol = query.get("symbol", [""])[0].strip().upper()
                raw_state = query.get("state", ["ALL"])[0].strip().upper()
                try:
                    if raw_symbol and not all(c.isalnum() or c in ("-", "&", "_") for c in raw_symbol):
                        raise ValueError("symbol contains invalid characters")
                    lim = int(query.get("limit", ["25"])[0])
                    if lim < 1 or lim > 50:
                        raise ValueError("limit must be between 1 and 50")
                    off = int(query.get("offset", ["0"])[0])
                    if off < 0:
                        raise ValueError("offset must be >= 0")
                    min_turn = float(query.get("min_turnover_cr", ["1.0"])[0])
                    if min_turn < 0:
                        raise ValueError("min_turnover_cr must be >= 0")
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                try:
                    payload = runtime.get_opportunity_lifecycle_payload(
                        archive_source=archive,
                        symbol=raw_symbol or None,
                        state=raw_state,
                        limit=lim,
                        offset=off,
                        min_turnover_cr=min_turn,
                    )
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                    return
                self._send_json(200, payload, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/charts/instruments":
                self._send_json(
                    200,
                    {
                        "instruments": runtime.chart_service.list_supported_instruments(),
                        "timeframes": list(SUPPORTED_CHART_TIMEFRAMES),
                    },
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/charts/ohlcv":
                symbol = query.get("symbol", ["NIFTY 50"])[0]
                timeframe = query.get("timeframe", ["5m"])[0]
                session_date = query.get("session_date", [None])[0]
                fetch_broker = query.get("fetch_broker", ["0"])[0] == "1"
                try:
                    limit = int(query.get("limit", ["240"])[0])
                except ValueError:
                    limit = 240
                try:
                    with runtime._health_lock:
                        health_snap = runtime.health.evaluate(power_status=runtime.power_monitor.get_status())
                    payload = runtime.chart_service.get_chart_payload(
                        symbol=symbol,
                        timeframe=timeframe,
                        session_date=session_date if session_date else None,
                        limit=limit,
                        provider=runtime.provider,
                        allow_broker_fetch=fetch_broker,
                        health_snapshot=health_snap,
                    )
                    self._send_json(
                        200,
                        redact_payload(
                            payload,
                            extra_secrets=runtime._collect_all_secrets(),
                            environ=runtime.environ,
                        ),
                        allowed_origin=dec.allowed_origin,
                    )
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/research/sessions":
                symbol = query.get("symbol", ["NIFTY"])[0]
                self._send_json(
                    200,
                    runtime.research_service.list_available_sessions(symbol=symbol),
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/research/session":
                symbol = query.get("symbol", ["NIFTY"])[0]
                sess_date = query.get("date", ["2026-11-02"])[0]
                tf = query.get("timeframe", ["5m"])[0]
                policy = query.get("overlapping_policy", ["SINGLE_ACTIVE_SEQUENCE"])[0]
                self._send_json(
                    200,
                    runtime.research_service.run_session_analysis(
                        symbol=symbol,
                        session_date=sess_date,
                        timeframe=tf,
                        overlapping_policy=policy,
                    ),
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/research/multi-session":
                symbol = query.get("symbol", ["NIFTY"])[0]
                start_date = query.get("start_date", ["2026-11-02"])[0]
                end_date = query.get("end_date", ["2026-11-06"])[0]
                tf = query.get("timeframe", ["5m"])[0]
                policy = query.get("overlapping_policy", ["SINGLE_ACTIVE_SEQUENCE"])[0]
                self._send_json(
                    200,
                    runtime.research_service.run_multi_session_analysis(
                        symbol=symbol,
                        start_date=start_date,
                        end_date=end_date,
                        timeframe=tf,
                        overlapping_policy=policy,
                    ),
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/universe":
                stocks, snap = runtime._active_stock_universe()
                summary = [
                    {
                        "symbol": s["symbol"],
                        "name": s["name"],
                        "category": s.get("category", "LargeCap"),
                        "cmp": s["candles"][-1]["close"] if s.get("candles") else s.get("cmp"),
                        "lot_size": s.get("lot_size", 250),
                    }
                    for s in stocks
                ]
                self._send_json(
                    200,
                    {
                        "total": len(summary),
                        "stocks": summary,
                        "data_status": snap["data_status"],
                        "failure_reasons": snap["failure_reasons"],
                    },
                    allowed_origin=dec.allowed_origin,
                )
                return

            if path == "/api/admin/research/status":
                principal = "HOME_OWNER" if dec.is_owner_verified else (dec.device_id or "ADMIN")
                try:
                    res = runtime.research_exports.get_research_status()
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/status", str(res.get("latest_research_date") or "NONE"), "json", "SUCCESS")
                    self._send_json(200, res, allowed_origin=dec.allowed_origin)
                except Exception as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/status", "NONE", "json", "ERROR", type(exc).__name__)
                    self._send_json(500, {"error": redact_runtime_text(str(exc), environ=runtime.environ)}, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/admin/research/daily-report":
                principal = "HOME_OWNER" if dec.is_owner_verified else (dec.device_id or "ADMIN")
                d_arg = query.get("date", [""])[0]
                fmt_arg = query.get("format", ["md"])[0]
                try:
                    data, ctype, fname = runtime.research_exports.export_daily_report(d_arg, fmt_arg)
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/daily-report", d_arg, fmt_arg, "SUCCESS")
                    self._send_bytes(200, data, ctype, filename=fname, allowed_origin=dec.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/daily-report", d_arg or "INVALID", fmt_arg, "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/daily-report", d_arg or "MISSING", fmt_arg, "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/admin/research/package":
                principal = "HOME_OWNER" if dec.is_owner_verified else (dec.device_id or "ADMIN")
                d_arg = query.get("date", [""])[0]
                try:
                    data, ctype, fname = runtime.research_exports.export_research_package(d_arg)
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/package", d_arg, "zip", "SUCCESS")
                    self._send_bytes(200, data, ctype, filename=fname, allowed_origin=dec.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/package", d_arg or "INVALID", "zip", "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/research/package", d_arg or "MISSING", "zip", "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/admin/eod/history":
                principal = "HOME_OWNER" if dec.is_owner_verified else (dec.device_id or "ADMIN")
                try:
                    lim = max(1, min(100, int(query.get("limit", ["30"])[0])))
                    res = runtime.research_exports.get_eod_history(limit=lim)
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/history", f"last_{lim}", "json", "SUCCESS")
                    self._send_json(200, res, allowed_origin=dec.allowed_origin)
                except Exception as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/history", "N/A", "json", "ERROR", type(exc).__name__)
                    self._send_json(400, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/admin/eod/file":
                principal = "HOME_OWNER" if dec.is_owner_verified else (dec.device_id or "ADMIN")
                d_arg = query.get("date", [""])[0]
                kind_arg = query.get("kind", [""])[0]
                try:
                    data, ctype, fname = runtime.research_exports.export_eod_file(d_arg, kind_arg)
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/file", d_arg, kind_arg, "SUCCESS")
                    self._send_bytes(200, data, ctype, filename=fname, allowed_origin=dec.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/file", d_arg or "INVALID", kind_arg or "INVALID", "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/file", d_arg or "MISSING", kind_arg or "MISSING", "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                return

            if path == "/api/admin/eod/package":
                principal = "HOME_OWNER" if dec.is_owner_verified else (dec.device_id or "ADMIN")
                d_arg = query.get("date", [""])[0]
                inc = query.get("include_reports", ["0"])[0] in ("1", "true", "True")
                try:
                    data, ctype, fname = runtime.research_exports.export_eod_package(d_arg, include_reports=inc)
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/package", d_arg, f"zip_reports_{int(inc)}", "SUCCESS")
                    self._send_bytes(200, data, ctype, filename=fname, allowed_origin=dec.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/package", d_arg or "INVALID", "zip", "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "GET:/api/admin/eod/package", d_arg or "MISSING", "zip", "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=dec.allowed_origin)
                return

            self._send_json(404, {"error": "Endpoint not found"}, allowed_origin=dec.allowed_origin)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            decision = self._authorize(path, "POST", query=parsed.query)
            if decision is None:
                return

            try:
                content_length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                content_length = 0
            if content_length < 0 or content_length > 1_048_576:
                self._send_json(413, {"error": "Request payload too large"}, allowed_origin=decision.allowed_origin)
                return
            body = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
                if not isinstance(payload, dict):
                    payload = {}
            except Exception:
                self._send_json(400, {"error": "Invalid JSON body"}, allowed_origin=decision.allowed_origin)
                return

            if (
                payload.get("execute_order")
                or payload.get("place_order")
                or payload.get("order_execution_enabled")
            ):
                self._send_json(
                    403,
                    {
                        "error": "Order execution is strictly disabled in TradeLens AI.",
                        "reason_code": "ORDER_EXECUTION_DISABLED",
                        "order_execution_enabled": False,
                    },
                    allowed_origin=decision.allowed_origin,
                )
                return

            if path == "/api/remote/challenge":
                chg_data, chg_decision = runtime.remote_access.issue_auth_challenge(
                    device_id=str(payload.get("device_id", "")),
                    client_ip=decision.client_ip or self.client_address[0],
                    ttl_seconds=payload.get("ttl_seconds"),
                )
                if not chg_decision.allowed or not chg_data:
                    self._send_json(
                        chg_decision.status_code,
                        {
                            "error": chg_decision.message,
                            "reason_code": chg_decision.reason_code,
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                self._send_json(200, chg_data, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/remote/auth":
                if payload.get("device_secret") and not payload.get("signature"):
                    self._send_json(
                        401,
                        {
                            "error": "Shared device_secret authentication has been retired. Use cryptographic challenge signature.",
                            "reason_code": "LEGACY_SHARED_SECRET_NOT_SUPPORTED",
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                if payload.get("owner_secret"):
                    self._send_json(
                        400,
                        {
                            "error": (
                                "TRADELENS_OWNER_SECRET must stay exclusively on Home Mac and cannot be used or transmitted "
                                "for remote workstation authentication; authenticate using your approved device key challenge signature."
                            ),
                            "reason_code": "OWNER_SECRET_NOT_PERMITTED_IN_REMOTE_AUTH",
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                session_data, auth_decision = runtime.remote_access.authenticate_remote_session(
                    device_id=str(payload.get("device_id", "")),
                    challenge_id=str(payload.get("challenge_id", "")),
                    signature_b64=str(payload.get("signature", payload.get("signature_b64", ""))),
                    client_ip=decision.client_ip or self.client_address[0],
                    ttl_seconds=payload.get("ttl_seconds"),
                )
                if not auth_decision.allowed or not session_data:
                    self._send_json(
                        auth_decision.status_code,
                        {
                            "error": auth_decision.message,
                            "reason_code": auth_decision.reason_code,
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                session_data["engine"] = runtime.get_health_payload()
                # Emit newly issued Bearer token once over no-store channel without redact scrubbing it
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self._send_headers_list(
                    build_security_headers(allowed_origin=decision.allowed_origin, is_html=False)
                )
                self.end_headers()
                self.wfile.write(json.dumps(session_data, indent=2).encode("utf-8"))
                return

            if path == "/api/remote/heartbeat":
                health_snap = runtime.get_health_payload()
                self._send_json(
                    200,
                    {
                        "heartbeat": "recorded",
                        "device_id": decision.device_id,
                        "proves_live_market_data": False,
                        "health": health_snap,
                    },
                    allowed_origin=decision.allowed_origin,
                )
                return

            if path == "/api/remote/logout":
                auth_hdr = self.headers.get("Authorization", "")
                token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
                revoked = runtime.remote_access.revoke_session_by_token(token, reason="EXPLICIT_LOGOUT")
                self._send_json(200, {"logged_out": revoked}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/broker/authenticate":
                snap = runtime.authenticate_broker(verify_fresh_tick=bool(payload.get("verify_fresh_tick", True)))
                status = 200 if snap["signals"]["broker_auth_status"] == BrokerAuthState.AUTHENTICATED else 503
                self._send_json(status, snap, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/broker/logout":
                snap = runtime.logout_broker()
                self._send_json(200, snap, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/brokers/preferences":
                try:
                    updated = runtime.set_broker_preference(
                        purpose=str(payload.get("purpose", "")),
                        provider_id=payload.get("provider_id"),
                    )
                    self._send_json(200, updated, allowed_origin=decision.allowed_origin)
                except ValueError as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path in {"/api/brokers/subscriptions", "/api/brokers/subscriptions/unsubscribe"}:
                raw_syms = payload.get("symbols")
                if isinstance(raw_syms, str):
                    syms = [s.strip().upper() for s in raw_syms.split(",") if s.strip()]
                elif isinstance(raw_syms, list):
                    syms = [str(s or "").strip().upper() for s in raw_syms if str(s or "").strip()]
                else:
                    syms = []
                exchange = str(payload.get("exchange") or "NSE").strip().upper()
                if not syms or len(syms) > 20:
                    self._send_json(
                        400,
                        {"error": "Provide between 1 and 20 symbols."},
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                if exchange != "NSE":
                    self._send_json(
                        400,
                        {"error": f"Unsupported exchange '{exchange}'. Only NSE is supported."},
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                if path == "/api/brokers/subscriptions":
                    res = runtime.request_symbol_subscriptions(symbols=syms, exchange=exchange)
                else:
                    res = runtime.unsubscribe_symbols(symbols=syms, exchange=exchange)
                self._send_json(200, res, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/recommendations/journal/capture":
                archive = str(payload.get("archive_source") or "candidate_34").strip()
                include_vetoes = bool(payload.get("include_scan_vetoes", True))
                res = runtime.capture_recommendation_snapshots(
                    archive_source=archive,
                    include_scan_vetoes=include_vetoes,
                )
                self._send_json(200 if res.get("ok") else 500, res, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/recommendations/outcomes/evaluate":
                from backend.app.core.recommendation_outcomes import evaluate_journal_eod_outcomes

                archive = str(payload.get("archive_source") or "candidate_34").strip()
                bid = str(payload.get("batch_id") or "").strip() or None
                raw_hz = payload.get("horizons")
                horizons = tuple(str(h).strip().upper() for h in raw_hz) if isinstance(raw_hz, list) and raw_hz else ("1D", "3D", "5D", "10D")
                try:
                    res = evaluate_journal_eod_outcomes(
                        journal=runtime.recommendation_journal,
                        data_root=runtime.public_nse_eod.data_root,
                        archive_source=archive,
                        horizons=horizons,
                        batch_id=bid,
                    )
                    self._send_json(200 if res.get("ok") else 500, res, allowed_origin=decision.allowed_origin)
                except ValueError as ve:
                    self._send_json(400, {"error": str(ve)}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/brokers/zerodha/login-url":
                res = runtime.zerodha_adapter.initiate_login()
                code = 200 if res.get("status") == "READY" else 400
                self._send_json(
                    code,
                    res,
                    allowed_origin=decision.allowed_origin,
                    preserve_fields=("login_url",) if res.get("status") == "READY" else (),
                )
                return

            if path == "/api/brokers/zerodha/logout":
                revoke_broker = bool(payload.get("revoke_broker_session", False))
                res = runtime.zerodha_adapter.logout(revoke_broker_session=revoke_broker)
                redacted = redact_payload(
                    res,
                    extra_secrets=runtime._collect_all_secrets(),
                    environ=runtime.environ,
                )
                self._send_json(200, redacted, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/brokers/groww/authenticate":
                forbidden_keys = {"api_key", "api_secret", "checksum", "token", "access_token", "groww_api_key", "groww_api_secret"}
                if any(str(k).strip().lower() in forbidden_keys for k in payload.keys()):
                    self._send_json(
                        400,
                        {
                            "provider_id": "groww",
                            "status": "INVALID_REQUEST",
                            "authenticated": False,
                            "reason": "Credentials must not be supplied in request body; configure backend .env only.",
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                    return
                res = runtime.groww_adapter.authenticate()
                st = res.get("status")
                code = 200 if st == "AUTHENTICATED" else (429 if st == "RATE_LIMITED" else (401 if st == "AUTH_REQUIRED" else (503 if st == "UNAVAILABLE" else 400)))
                redacted = redact_payload(
                    res,
                    extra_secrets=runtime._collect_all_secrets(),
                    environ=runtime.environ,
                )
                self._send_json(code, redacted, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/brokers/groww/logout":
                res = runtime.groww_adapter.logout()
                redacted = redact_payload(
                    res,
                    extra_secrets=runtime._collect_all_secrets(),
                    environ=runtime.environ,
                )
                self._send_json(200, redacted, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/public-eod/sync":
                from backend.app.runtime.eod_sync import run_eod_sync
                res = run_eod_sync(
                    data_root=runtime.public_nse_eod.data_root,
                    state_dir=runtime.state_dir,
                    on_sync_complete=lambda sync_res: runtime.capture_recommendation_snapshots(
                        archive_source=str(sync_res.get("archive_source") or "candidate_34"),
                        event_source="EOD_SYNC_COMPLETION",
                        generation_event_id=(
                            f"eod:{sync_res.get('archive_source') or 'candidate_34'}:"
                            f"{sync_res.get('last_validated_session_date') or 'none'}"
                        ),
                    ),
                )
                code = 200 if res.get("ok") else (202 if res.get("sync_state") == "WAITING FOR NSE PUBLICATION" else 502)
                self._send_json(code, res, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/runtime/shutdown":
                reason = str(payload.get("reason") or "OWNER_API_SHUTDOWN")
                self._send_json(200, runtime.request_owner_shutdown(reason=reason), allowed_origin=decision.allowed_origin)
                return

            if path == "/api/remote/devices/register":
                try:
                    owner_sec = self.headers.get("X-TradeLens-Owner-Secret") or str(payload.get("owner_secret", ""))
                    raw_ips = payload.get("allowed_ips")
                    allowed_ips_arg = list(raw_ips) if isinstance(raw_ips, list) else None
                    rec = runtime.remote_access.register_device(
                        device_id=str(payload.get("device_id", "")),
                        device_name=str(payload.get("device_name", "")),
                        public_key_pem=str(payload.get("public_key_pem", "")),
                        owner_secret=owner_sec,
                        approve=bool(payload.get("approve", True)),
                        allow_re_enroll=bool(payload.get("allow_re_enroll", False)),
                        allowed_ips=allowed_ips_arg,
                    )
                    self._send_json(
                        200,
                        {
                            "status": "REGISTERED",
                            "device_id": rec.device_id,
                            "device_status": rec.status,
                            "public_key_fingerprint": rec.public_key_fingerprint,
                            "allowed_ips": list(rec.allowed_ips),
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(400, {"error": redact_runtime_text(str(exc), environ=runtime.environ)}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/remote/devices/approve":
                try:
                    owner_sec = self.headers.get("X-TradeLens-Owner-Secret") or str(payload.get("owner_secret", ""))
                    raw_ips = payload.get("allowed_ips")
                    allowed_ips_arg = list(raw_ips) if isinstance(raw_ips, list) else None
                    rec = runtime.remote_access.approve_device(
                        device_id=str(payload.get("device_id", "")),
                        owner_secret=owner_sec,
                        activate=bool(payload.get("activate", True)),
                        allowed_ips=allowed_ips_arg,
                    )
                    self._send_json(
                        200,
                        {
                            "status": "APPROVED",
                            "device_id": rec.device_id,
                            "device_status": rec.status,
                            "public_key_fingerprint": rec.public_key_fingerprint,
                            "allowed_ips": list(rec.allowed_ips),
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(400, {"error": redact_runtime_text(str(exc), environ=runtime.environ)}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/remote/devices/revoke":
                try:
                    owner_sec = self.headers.get("X-TradeLens-Owner-Secret") or str(payload.get("owner_secret", ""))
                    cnt = runtime.remote_access.revoke_device(
                        device_id=str(payload.get("device_id", "")),
                        owner_secret=owner_sec,
                        reason=str(payload.get("reason", "OWNER_REVOKED")),
                    )
                    self._send_json(
                        200,
                        {"status": "REVOKED", "revoked_sessions_count": cnt},
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/remote/devices/remove":
                try:
                    owner_sec = self.headers.get("X-TradeLens-Owner-Secret") or str(payload.get("owner_secret", ""))
                    res = runtime.remote_access.remove_device(
                        device_id=str(payload.get("device_id", "")),
                        owner_secret=owner_sec,
                        require_revoked=bool(payload.get("require_revoked", True)),
                        reason=str(payload.get("reason", "REMOVED_BY_OWNER")),
                    )
                    self._send_json(200, res, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/setup/run-task":
                try:
                    if not decision.is_loopback or not decision.is_owner_verified:
                        raise PermissionError("HOME_OWNER_ONLY_OPERATION")
                    raw_extra = payload.get("extra_args")
                    if raw_extra not in (None, {}):
                        raise ValueError("HTTP_EXTRA_ARGS_NOT_ALLOWED")
                    res = runtime.stage_b_setup.run_allowlisted_task(
                        task_id=str(payload.get("task_id", "")),
                        confirmed=bool(payload.get("confirmed", False)),
                        audit_note=str(payload.get("audit_note", "")),
                        is_loopback=bool(decision.is_loopback),
                        extra_args=None,
                        called_from_http=True,
                    )
                    self._send_json(200, res, allowed_origin=decision.allowed_origin)
                except PermissionError as exc:
                    self._send_json(
                        403,
                        {
                            "error": redact_runtime_text(str(exc), environ=runtime.environ),
                            "reason_code": "SETUP_ACTION_FORBIDDEN",
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/setup/step/confirm":
                try:
                    if not decision.is_loopback or not decision.is_owner_verified:
                        raise PermissionError("HOME_OWNER_ONLY_OPERATION")
                    res = runtime.stage_b_setup.confirm_manual_step(
                        step_id=str(payload.get("step_id", "")),
                        confirmed=bool(payload.get("confirmed", False)),
                        audit_note=str(payload.get("audit_note", "")),
                        is_loopback=bool(decision.is_loopback),
                    )
                    self._send_json(200, res, allowed_origin=decision.allowed_origin)
                except PermissionError as exc:
                    self._send_json(
                        403,
                        {
                            "error": redact_runtime_text(str(exc), environ=runtime.environ),
                            "reason_code": "SETUP_CONFIRMATION_FORBIDDEN",
                        },
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/positions/monitor":
                try:
                    positions = payload.get("positions", [])
                    stocks, snap = runtime._active_stock_universe()
                    active_prov = runtime.provider if snap["data_status"] == "LIVE" else runtime.fallback_provider
                    profiles = {
                        s["symbol"]: evaluate_single_stock_full_profile(s, source_provider=active_prov)
                        for s in stocks
                        if s.get("candles")
                    }
                    alerts = monitor_open_positions(positions, profiles)
                    self._send_json(
                        200,
                        {"alerts": alerts, "data_status": snap["data_status"]},
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/admin/research/shareable-report":
                principal = "HOME_OWNER" if decision.is_owner_verified else (decision.device_id or "ADMIN")
                q_params = parse_qs(parsed.query)
                d_arg = str(q_params.get("date", [payload.get("date", "")])[0])
                mode = str(q_params.get("mode", [payload.get("mode", "pdf")])[0]).lower()
                try:
                    pdf_bytes, ctype, fname, copy_text = runtime.research_exports.export_shareable_report(d_arg)
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/research/shareable-report", d_arg, mode, "SUCCESS")
                    if mode == "copy":
                        self._send_json(200, {"date": d_arg, "filename": fname, "copyable_text": copy_text}, allowed_origin=decision.allowed_origin)
                    else:
                        self._send_bytes(200, pdf_bytes, ctype, filename=fname, allowed_origin=decision.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/research/shareable-report", d_arg or "INVALID", mode, "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=decision.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/research/shareable-report", d_arg or "MISSING", mode, "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/admin/eod/acquire":
                principal = "HOME_OWNER" if decision.is_owner_verified else (decision.device_id or "ADMIN")
                q_params = parse_qs(parsed.query)
                d_arg = str(q_params.get("date", [payload.get("date", "")])[0])
                try:
                    acq = runtime.research_exports.acquire_nse_eod_session(d_arg)
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/acquire", d_arg, "nse_bhavcopy", "SUCCESS")
                    self._send_json(200, acq, allowed_origin=decision.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/acquire", d_arg or "INVALID", "nse_bhavcopy", "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=decision.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/acquire", d_arg or "MISSING", "nse_bhavcopy", "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/acquire", d_arg or "ERROR", "nse_bhavcopy", "ERROR", type(exc).__name__)
                    self._send_json(502, {"error": redact_runtime_text(str(exc), environ=runtime.environ)}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/admin/eod/import":
                principal = "HOME_OWNER" if decision.is_owner_verified else (decision.device_id or "ADMIN")
                src_arg = str(payload.get("source_dir", "") or "").strip()
                try:
                    imp = runtime.research_exports.import_local_archive(src_arg)
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/import", src_arg or "LOCAL", "archive_import", "SUCCESS")
                    self._send_json(200, imp, allowed_origin=decision.allowed_origin)
                except ValueError as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/import", src_arg or "INVALID", "archive_import", "ERROR", "INVALID_ARGUMENT")
                    self._send_json(400, {"error": str(exc)}, allowed_origin=decision.allowed_origin)
                except FileNotFoundError as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/import", src_arg or "MISSING", "archive_import", "ERROR", "NOT_FOUND")
                    self._send_json(404, {"error": str(exc)}, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    runtime.research_exports.record_audit(principal, "POST:/api/admin/eod/import", src_arg or "ERROR", "archive_import", "ERROR", type(exc).__name__)
                    self._send_json(500, {"error": redact_runtime_text(str(exc), environ=runtime.environ)}, allowed_origin=decision.allowed_origin)
                return

            if path == "/api/verify-tip":
                try:
                    symbol = str(payload.get("symbol", "")).strip().upper()
                    instrument_type = str(payload.get("instrument_type", "CE")).strip().upper()
                    tip_entry = float(payload.get("tip_entry", 0.0))
                    tip_sl = float(payload.get("tip_sl", 0.0))
                    tip_target_1 = float(payload.get("tip_target_1", 0.0))
                    tip_target_2 = float(payload.get("tip_target_2", 0.0)) if payload.get("tip_target_2") else None
                    strike_price = float(payload.get("strike_price", 0.0)) if payload.get("strike_price") else None
                    lots = int(payload.get("lots", 1))
                    user_capital = float(payload.get("user_capital", runtime.ledger.data.get("initial_capital", 50000.0)))
                    max_risk_pct = float(payload.get("max_risk_pct", 3.0))

                    stocks, snap = runtime._active_stock_universe()
                    target_stock = next((s for s in stocks if s["symbol"] == symbol), None)
                    live_quote = None
                    if target_stock:
                        cmp_price = target_stock["candles"][-1]["close"] if target_stock.get("candles") else target_stock.get("cmp", tip_entry)
                        lot_size = target_stock.get("lot_size", 250)
                        live_quote = {"ltp": cmp_price, "lot_size": lot_size, "option_ltp": tip_entry}

                    result = verify_tip_setup(
                        symbol=symbol,
                        instrument_type=instrument_type,
                        tip_entry=tip_entry,
                        tip_sl=tip_sl,
                        tip_target_1=tip_target_1,
                        tip_target_2=tip_target_2,
                        strike_price=strike_price,
                        lots=lots,
                        user_capital=user_capital,
                        max_risk_pct=max_risk_pct,
                        stock_record=target_stock,
                        live_quote=live_quote,
                    )
                    result["data_status"] = snap["data_status"]
                    self._send_json(200, result, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/research/replay":
                try:
                    symbol = str(payload.get("symbol") or "NIFTY")
                    sess_date = str(payload.get("date") or "2026-11-02")
                    tf = str(payload.get("timeframe") or "5m")
                    policy = str(payload.get("overlapping_policy") or "SINGLE_ACTIVE_SEQUENCE")
                    result = runtime.research_service.run_session_analysis(
                        symbol=symbol,
                        session_date=sess_date,
                        timeframe=tf,
                        overlapping_policy=policy,
                    )
                    self._send_json(200, result, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path in ("/api/research/multi-session", "/api/research/multi-replay"):
                try:
                    symbol = str(payload.get("symbol") or "NIFTY")
                    start_date = str(payload.get("start_date") or "2026-11-02")
                    end_date = str(payload.get("end_date") or "2026-11-06")
                    tf = str(payload.get("timeframe") or "5m")
                    policy = str(payload.get("overlapping_policy") or "SINGLE_ACTIVE_SEQUENCE")
                    result = runtime.research_service.run_multi_session_analysis(
                        symbol=symbol,
                        start_date=start_date,
                        end_date=end_date,
                        timeframe=tf,
                        overlapping_policy=policy,
                    )
                    self._send_json(200, result, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/ledger/trade":
                try:
                    summary = runtime.ledger.record_trade(
                        symbol=payload.get("symbol", ""),
                        instrument_type=payload.get("type", "CE"),
                        lots=int(payload.get("lots", 1)),
                        entry_price=float(payload.get("entry_price", 0.0)),
                        exit_price=float(payload.get("exit_price", 0.0)),
                        lot_size=int(payload.get("lot_size", 250)),
                        notes=payload.get("notes", ""),
                    )
                    self._send_json(200, summary, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/ledger/trade/delete":
                try:
                    summary = runtime.ledger.delete_trade(payload.get("id", ""))
                    self._send_json(200, summary, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/ledger/clear":
                try:
                    self._send_json(200, runtime.ledger.clear_all_trades(), allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/ledger/import-chat":
                try:
                    self._send_json(200, runtime.ledger.load_chat_history(), allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/ledger/settings":
                try:
                    initial_capital = float(payload.get("initial_capital", 50000.0))
                    max_daily_loss_pct = float(payload.get("max_daily_loss_pct", 5.0))
                    self._send_json(
                        200,
                        runtime.ledger.update_settings(initial_capital, max_daily_loss_pct),
                        allowed_origin=decision.allowed_origin,
                    )
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/personal-watchlist/add":
                try:
                    res = runtime.personal_watchlist.add_item(
                        symbol=payload.get("symbol"),
                        isin=payload.get("isin"),
                        instrument_name=payload.get("instrument_name"),
                        exchange=payload.get("exchange", "NSE"),
                        source_archive=payload.get("source_archive"),
                        observation_date=payload.get("observation_date"),
                    )
                    self._send_json(200, res, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            if path == "/api/personal-watchlist/remove":
                try:
                    res = runtime.personal_watchlist.remove_item(
                        key=payload.get("key"),
                        symbol=payload.get("symbol"),
                        isin=payload.get("isin"),
                    )
                    self._send_json(200, res, allowed_origin=decision.allowed_origin)
                except Exception as exc:
                    self._send_json(
                        400,
                        {"error": redact_runtime_text(str(exc), environ=runtime.environ)},
                        allowed_origin=decision.allowed_origin,
                    )
                return

            self._send_json(404, {"error": "Endpoint not found"}, allowed_origin=decision.allowed_origin)

    return TradeLensAPIHandler


def _is_loopback_bind(host: str) -> bool:
    clean = (host or "").strip().lower()
    if clean == "localhost":
        return True
    try:
        return _parse_ip_clean(clean).is_loopback
    except ValueError:
        return False


def build_api_server(
    port: int = 8000,
    bind_host: str = "127.0.0.1",
    runtime: Optional[TradeLensAppRuntime] = None,
    tls_certfile: Optional[str | Path] = None,
    tls_keyfile: Optional[str | Path] = None,
    allow_insecure_remote_http: bool = False,
) -> Tuple[ThreadingTradeLensServer, TradeLensAppRuntime]:
    rt = runtime or TradeLensAppRuntime(enable_startup_eod_recovery=True)
    safe_host = validate_bind_host(bind_host, allowed_vpn_cidrs=rt.remote_access.allowed_vpn_cidrs)
    if not _is_loopback_bind(safe_host) and not allow_insecure_remote_http:
        if not tls_certfile or not tls_keyfile:
            raise ValueError(
                "TLS certificate and key (--tls-cert/--tls-key or TRADELENS_TLS_CERT_FILE/TRADELENS_TLS_KEY_FILE) "
                "are required when binding to a non-loopback remote VPN interface."
            )
    httpd = ThreadingTradeLensServer((safe_host, int(port)), make_api_handler(rt))
    tls_on = wrap_server_tls(httpd, tls_certfile=tls_certfile, tls_keyfile=tls_keyfile)
    rt.remote_access.tls_enabled = tls_on
    rt.httpd = httpd
    return httpd, rt


def run_server(port: int = 8000, bind_host: Optional[str] = None) -> None:
    prelim_env = read_env_dict(require_strict_perms=False)
    host = bind_host or prelim_env.get("TRADELENS_BIND_HOST", "127.0.0.1")
    remote_mode = (
        prelim_env.get("TRADELENS_REMOTE_ACCESS_ENABLED", "0").strip() == "1"
        or bool(prelim_env.get("TRADELENS_ALLOWED_VPN_CIDRS", "").strip())
        or bool(prelim_env.get("TRADELENS_ALLOWED_PEER_IPS", "").strip())
        or not _is_loopback_bind(host)
    )
    load_env(require_strict_perms=remote_mode)
    host = bind_host or os.environ.get("TRADELENS_BIND_HOST", "127.0.0.1")
    cert = os.environ.get("TRADELENS_TLS_CERT_FILE")
    key = os.environ.get("TRADELENS_TLS_KEY_FILE")
    httpd, rt = build_api_server(port=port, bind_host=host, tls_certfile=cert, tls_keyfile=key)
    scheme = "https" if rt.remote_access.tls_enabled else "http"
    rt.logger.info("TradeLens AI Home Backend listening strictly on %s://%s:%s (no public listener)", scheme, host, port)

    admin_httpd: Optional[ThreadingTradeLensServer] = None
    if not _is_loopback_bind(host):
        raw_admin_port = os.environ.get("TRADELENS_LOCAL_ADMIN_PORT", "").strip()
        if raw_admin_port.lower() not in {"0", "off", "false", "disabled"}:
            if raw_admin_port:
                local_admin_port = int(raw_admin_port)
            else:
                local_admin_port = port + 1 if (port > 0 and port + 1 != 8080) else (port + 2 if port > 0 else 0)
            if local_admin_port > 0:
                admin_httpd = ThreadingTradeLensServer(("127.0.0.1", local_admin_port), make_api_handler(rt))
                admin_thread = threading.Thread(
                    target=admin_httpd.serve_forever,
                    name="tradelens-loopback-admin",
                    daemon=True,
                )
                admin_thread.start()
                rt.logger.info(
                    "TradeLens AI Owner Loopback Admin listening strictly on http://127.0.0.1:%s",
                    local_admin_port,
                )

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        rt.logger.info("Received KeyboardInterrupt; shutting down cleanly.")
    finally:
        rt.shutdown_eod_recovery(timeout=2.0)
        rt.ws_feed.stop(reason="SERVER_EXIT")
        rt.chart_service.flush_all()
        rt.power_monitor.mark_clean_shutdown(reason="SERVER_EXIT")
        if admin_httpd is not None:
            admin_httpd.shutdown()
            admin_httpd.server_close()
        httpd.server_close()


if __name__ == "__main__":
    server_port = int(os.environ.get("PORT", 8000))
    server_host = os.environ.get("TRADELENS_BIND_HOST", "127.0.0.1")
    run_server(port=server_port, bind_host=server_host)
