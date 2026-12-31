"""
TradeLens AI - Angel One SmartWebSocket V2 Continuous Market-Data Feed

Implements the verified SmartAPI WebSocket V2 protocol:
- Endpoint: wss://smartapisocket.angelone.in/smart-stream
- Auth headers: Authorization, x-api-key, x-client-code, x-feed-token
- JSON subscribe/unsubscribe control frames (action=1/0, mode=1/2/3, exchangeType=1..)
- Heartbeat text frames: "ping" every 10s, server "pong"
- Little-endian binary tick packet decoding (LTP=51B, Quote=123B, SnapQuote>=131B)
- Pure Python stdlib TLS RFC 6455 transport (zero external dependencies) with injectable
  transport factory for deterministic mocked unit testing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import secrets
import socket
import ssl
import struct
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlparse


SMART_STREAM_WS_URL = "wss://smartapisocket.angelone.in/smart-stream"

MODE_LTP = 1
MODE_QUOTE = 2
MODE_SNAP_QUOTE = 3
MODE_DEPTH = 4
VALID_MODES = {MODE_LTP, MODE_QUOTE, MODE_SNAP_QUOTE, MODE_DEPTH}

ACTION_UNSUBSCRIBE = 0
ACTION_SUBSCRIBE = 1

EXCHANGE_NSE_CM = 1
EXCHANGE_NSE_FO = 2
EXCHANGE_BSE_CM = 3
EXCHANGE_BSE_FO = 4
EXCHANGE_MCX_FO = 5
EXCHANGE_NCX_FO = 7
EXCHANGE_CDE_FO = 13
VALID_EXCHANGE_TYPES = {
    EXCHANGE_NSE_CM,
    EXCHANGE_NSE_FO,
    EXCHANGE_BSE_CM,
    EXCHANGE_BSE_FO,
    EXCHANGE_MCX_FO,
    EXCHANGE_NCX_FO,
    EXCHANGE_CDE_FO,
}

HEARTBEAT_MESSAGE = "ping"
HEARTBEAT_INTERVAL_SEC = 10.0
MAX_SUBSCRIPTIONS_PER_SESSION = 1000
MAX_WS_FRAME_BYTES = 2 * 1024 * 1024
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WebSocketAuthError(Exception):
    """Raised when SmartAPI WebSocket rejects authentication credentials/tokens."""


class WebSocketProtocolError(Exception):
    """Raised on RFC 6455 transport or handshake protocol failures."""


class MalformedPacketError(Exception):
    """Raised when an incoming SmartAPI binary packet fails structural validation."""


class WebSocketTransport(Protocol):
    """Minimal transport interface satisfied by both stdlib TLS client and test mocks."""

    def connect(self, url: str, headers: Dict[str, str], timeout: float = 10.0) -> None: ...
    def send_text(self, payload: str) -> None: ...
    def recv_frame(self, timeout: float = 1.0) -> Optional[Tuple[int, bytes]]: ...
    def close(self) -> None: ...


def _parse_token_value(raw_bytes: bytes) -> str:
    """Decode null-terminated ASCII token slice per smartWebSocketV2.py."""
    idx = raw_bytes.find(b"\x00")
    clean = raw_bytes if idx < 0 else raw_bytes[:idx]
    try:
        return clean.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise MalformedPacketError(f"Non-ASCII instrument token bytes: {exc}") from exc


def _price_divisor(exchange_type: int) -> float:
    return 10000000.0 if exchange_type == EXCHANGE_CDE_FO else 100.0


def _epoch_to_utc_dt(raw_ts: int, assume_ms: bool = True) -> Optional[datetime]:
    if raw_ts <= 0:
        return None
    sec = raw_ts / 1000.0 if assume_ms or raw_ts > 10_000_000_000 else float(raw_ts)
    if sec < 946684800 or sec > 4102444800:  # Sanity bounds: 2000-01-01 .. 2100-01-01
        return None
    return datetime.fromtimestamp(sec, tz=timezone.utc)


def decode_smartapi_binary_packet(binary_data: bytes) -> Dict[str, Any]:
    """
    Decode a binary market-data packet per SmartAPI WebSocket V2 layout.

    Verified Little-Endian offsets:
    - 0:1   subscription_mode (B)
    - 1:2   exchange_type (B)
    - 2:27  token (25B null-terminated)
    - 27:35 sequence_number (q)
    - 35:43 exchange_timestamp in epoch ms (q)
    - 43:51 last_traded_price (q, scaled / 100.0 or 1e7 for CDE_FO)
    Mode 2/3 additional Quote fields (>= 123B):
    - 51:59 last_traded_quantity (q)
    - 59:67 average_traded_price (q)
    - 67:75 volume_trade_for_the_day (q)
    - 75:83 total_buy_quantity (d)
    - 83:91 total_sell_quantity (d)
    - 91:99 open_price_of_the_day (q)
    - 99:107 high_price_of_the_day (q)
    - 107:115 low_price_of_the_day (q)
    - 115:123 closed_price (q)
    Mode 3 extra timestamp (>= 131B):
    - 123:131 last_traded_timestamp (q)
    """
    if not isinstance(binary_data, (bytes, bytearray)) or len(binary_data) < 51:
        size = len(binary_data) if isinstance(binary_data, (bytes, bytearray)) else -1
        raise MalformedPacketError(f"Binary packet shorter than 51-byte minimum ({size} bytes).")

    buf = bytes(binary_data)
    mode = struct.unpack_from("<B", buf, 0)[0]
    exchange_type = struct.unpack_from("<B", buf, 1)[0]
    if mode not in VALID_MODES:
        raise MalformedPacketError(f"Unsupported SmartAPI subscription_mode={mode}.")
    if exchange_type not in VALID_EXCHANGE_TYPES:
        raise MalformedPacketError(f"Unsupported SmartAPI exchange_type={exchange_type}.")

    token = _parse_token_value(buf[2:27])
    if not token:
        raise MalformedPacketError("Empty instrument token in SmartAPI packet.")

    seq_num = struct.unpack_from("<q", buf, 27)[0]
    exch_ts_ms = struct.unpack_from("<q", buf, 35)[0]
    ltp_raw = struct.unpack_from("<q", buf, 43)[0]
    divisor = _price_divisor(exchange_type)
    ltp = ltp_raw / divisor
    if not math.isfinite(ltp) or ltp <= 0:
        raise MalformedPacketError(f"Invalid last_traded_price={ltp} for token {token}.")

    exch_dt = _epoch_to_utc_dt(exch_ts_ms, assume_ms=True)
    decoded: Dict[str, Any] = {
        "subscription_mode": mode,
        "exchange_type": exchange_type,
        "token": token,
        "sequence_number": seq_num,
        "exchange_timestamp_ms": exch_ts_ms if exch_ts_ms > 0 else None,
        "exchange_timestamp_utc": exch_dt,
        "exchange_timestamp_available": exch_dt is not None,
        "last_traded_price": round(ltp, 4),
    }

    if mode in (MODE_QUOTE, MODE_SNAP_QUOTE):
        if len(buf) < 123:
            raise MalformedPacketError(
                f"Quote/SnapQuote packet shorter than 123 bytes ({len(buf)} bytes) for token {token}."
            )
        ltq = struct.unpack_from("<q", buf, 51)[0]
        atp_raw = struct.unpack_from("<q", buf, 59)[0]
        vol = struct.unpack_from("<q", buf, 67)[0]
        buy_qty = struct.unpack_from("<d", buf, 75)[0]
        sell_qty = struct.unpack_from("<d", buf, 83)[0]
        open_raw = struct.unpack_from("<q", buf, 91)[0]
        high_raw = struct.unpack_from("<q", buf, 99)[0]
        low_raw = struct.unpack_from("<q", buf, 107)[0]
        close_raw = struct.unpack_from("<q", buf, 115)[0]

        decoded.update(
            {
                "last_traded_quantity": max(0, int(ltq)),
                "average_traded_price": round(atp_raw / divisor, 4) if atp_raw > 0 else None,
                "volume_trade_for_the_day": max(0, int(vol)),
                "total_buy_quantity": buy_qty if math.isfinite(buy_qty) and buy_qty >= 0 else 0.0,
                "total_sell_quantity": sell_qty if math.isfinite(sell_qty) and sell_qty >= 0 else 0.0,
                "open_price_of_the_day": round(open_raw / divisor, 4) if open_raw > 0 else None,
                "high_price_of_the_day": round(high_raw / divisor, 4) if high_raw > 0 else None,
                "low_price_of_the_day": round(low_raw / divisor, 4) if low_raw > 0 else None,
                "closed_price": round(close_raw / divisor, 4) if close_raw > 0 else None,
            }
        )

    if mode == MODE_SNAP_QUOTE and len(buf) >= 131:
        ltt_raw = struct.unpack_from("<q", buf, 123)[0]
        decoded["last_traded_timestamp_utc"] = _epoch_to_utc_dt(ltt_raw, assume_ms=False)

    return decoded


def build_smartapi_binary_packet(
    *,
    token: str,
    ltp: float,
    exchange_type: int = EXCHANGE_NSE_CM,
    mode: int = MODE_QUOTE,
    sequence_number: int = 1,
    exchange_timestamp_ms: int = 0,
    last_traded_quantity: int = 0,
    average_traded_price: float = 0.0,
    volume_trade_for_the_day: int = 0,
    total_buy_quantity: float = 0.0,
    total_sell_quantity: float = 0.0,
    open_price: float = 0.0,
    high_price: float = 0.0,
    low_price: float = 0.0,
    closed_price: float = 0.0,
    last_traded_timestamp: int = 0,
) -> bytes:
    """Encode a SmartAPI WebSocket V2 binary packet (used cleanly in tests)."""
    divisor = _price_divisor(exchange_type)
    tok_bytes = token.encode("ascii")[:25].ljust(25, b"\x00")
    head = (
        struct.pack("<BB", mode, exchange_type)
        + tok_bytes
        + struct.pack("<qqq", sequence_number, exchange_timestamp_ms, int(round(ltp * divisor)))
    )
    if mode == MODE_LTP:
        return head
    quote = struct.pack(
        "<qqqddqqqq",
        int(last_traded_quantity),
        int(round(average_traded_price * divisor)),
        int(volume_trade_for_the_day),
        float(total_buy_quantity),
        float(total_sell_quantity),
        int(round(open_price * divisor)),
        int(round(high_price * divisor)),
        int(round(low_price * divisor)),
        int(round(closed_price * divisor)),
    )
    if mode == MODE_SNAP_QUOTE:
        return head + quote + struct.pack("<q", int(last_traded_timestamp))
    return head + quote


class _StdlibTLSWebSocketConnection:
    """Pure Python stdlib RFC 6455 TLS WebSocket client."""

    def __init__(self) -> None:
        self._sock: Optional[ssl.SSLSocket] = None
        self._send_lock = threading.Lock()
        self._buf = bytearray()

    def connect(self, url: str, headers: Dict[str, str], timeout: float = 10.0) -> None:
        parsed = urlparse(url)
        if parsed.scheme.lower() != "wss":
            raise WebSocketProtocolError(f"Refusing non-TLS WebSocket URL scheme '{parsed.scheme}'.")
        host = parsed.hostname
        if not host:
            raise WebSocketProtocolError("WebSocket URL missing hostname.")
        port = parsed.port or 443
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        tls_sock.settimeout(timeout)

        ws_key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}" if parsed.port else f"Host: {host}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {ws_key}",
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in headers.items():
            req_lines.append(f"{k}: {v}")
        handshake_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8")

        try:
            tls_sock.sendall(handshake_req)
            resp_buf = bytearray()
            while b"\r\n\r\n" not in resp_buf:
                chunk = tls_sock.recv(4096)
                if not chunk:
                    raise WebSocketProtocolError("WebSocket server closed connection during handshake.")
                resp_buf.extend(chunk)
                if len(resp_buf) > 32768:
                    raise WebSocketProtocolError("WebSocket handshake response headers exceeded 32KB.")
        except Exception:
            try:
                tls_sock.close()
            except Exception:
                pass
            raise

        hdr_end = resp_buf.index(b"\r\n\r\n")
        head_text = bytes(resp_buf[:hdr_end]).decode("iso-8859-1", errors="replace")
        self._buf = bytearray(resp_buf[hdr_end + 4 :])
        lines = head_text.splitlines()
        if not lines:
            tls_sock.close()
            raise WebSocketProtocolError("Empty WebSocket handshake response.")
        parts = lines[0].split(None, 2)
        status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if status_code in (401, 403):
            tls_sock.close()
            raise WebSocketAuthError(f"Angel One WebSocket rejected authentication (HTTP {status_code}).")
        if status_code != 101:
            tls_sock.close()
            raise WebSocketProtocolError(f"WebSocket upgrade failed with HTTP {status_code}.")

        resp_hdrs: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                hk, hv = line.split(":", 1)
                resp_hdrs[hk.strip().lower()] = hv.strip()
        if resp_hdrs.get("sec-websocket-accept") != expected_accept:
            tls_sock.close()
            raise WebSocketProtocolError("Invalid Sec-WebSocket-Accept challenge verification.")

        self._sock = tls_sock

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise WebSocketProtocolError("WebSocket is not connected.")
        mask_key = secrets.token_bytes(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length <= 0xFFFF:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            sock.sendall(bytes(header) + masked)

    def send_text(self, payload: str) -> None:
        self._send_frame(0x1, payload.encode("utf-8"))

    def _read_exact(self, n: int, timeout: float) -> bytes:
        sock = self._sock
        if sock is None:
            raise WebSocketProtocolError("WebSocket is closed.")
        sock.settimeout(timeout)
        while len(self._buf) < n:
            chunk = sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket peer closed stream.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_frame(self, timeout: float = 1.0) -> Optional[Tuple[int, bytes]]:
        sock = self._sock
        if sock is None:
            return None
        message_opcode: Optional[int] = None
        fragments = bytearray()

        while True:
            try:
                b0, b1 = self._read_exact(2, timeout)
            except (TimeoutError, socket.timeout):
                return None if message_opcode is None else (message_opcode, bytes(fragments))
            except ssl.SSLWantReadError:
                return None

            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2, timeout))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8, timeout))[0]
            if length > MAX_WS_FRAME_BYTES:
                raise WebSocketProtocolError(f"WebSocket frame exceeded {MAX_WS_FRAME_BYTES} bytes.")

            mask_key = self._read_exact(4, timeout) if masked else b""
            payload = self._read_exact(length, timeout) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x9:  # Ping control frame -> immediate Pong reply
                try:
                    self._send_frame(0xA, payload)
                except Exception:
                    pass
                continue
            if opcode == 0xA:  # Pong control frame
                return (0xA, payload)
            if opcode == 0x8:  # Close frame
                return (0x8, payload)

            if opcode != 0x0:
                message_opcode = opcode
            fragments.extend(payload)
            if len(fragments) > MAX_WS_FRAME_BYTES:
                raise WebSocketProtocolError("Reassembled WebSocket message exceeded max size.")
            if fin:
                return (message_opcode if message_opcode is not None else 0x2, bytes(fragments))

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                with self._send_lock:
                    mask_key = secrets.token_bytes(4)
                    sock.sendall(bytes([0x88, 0x80]) + mask_key)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass


class AngelOneSmartWebSocketFeed:
    """
    Lifecycle-managed single-connection Angel One SmartWebSocket V2 feed worker.

    Safety invariants:
    - At most one active worker thread/connection per runtime instance.
    - Every callback carries `conn_gen`; stale callbacks are discarded.
    - Heartbeats ("ping"/"pong"), connect ACKs, and subscription ACKs NEVER advance
      market-data freshness timestamps.
    - Auth errors immediately halt reconnection.
    """

    def __init__(
        self,
        *,
        on_transport_state: Callable[[str, str, int], None],
        on_subscription_state: Callable[[str, int, str, int], None],
        on_tick: Callable[[Dict[str, Any], datetime, int], None],
        on_heartbeat_pong: Optional[Callable[[datetime, int], None]] = None,
        on_auth_expired: Optional[Callable[[str, int], None]] = None,
        on_packet_rejected: Optional[Callable[[str, int], None]] = None,
        on_subscription_ack: Optional[Callable[[str, bool, Tuple[str, ...], Optional[str], int], None]] = None,
        transport_factory: Optional[Callable[[], WebSocketTransport]] = None,
        logger: Optional[logging.Logger] = None,
        clock: Optional[Callable[[], datetime]] = None,
        mono_clock: Optional[Callable[[], float]] = None,
        ws_url: str = SMART_STREAM_WS_URL,
        heartbeat_interval_sec: float = HEARTBEAT_INTERVAL_SEC,
        reconnect_base_sec: float = 1.0,
        reconnect_max_sec: float = 30.0,
        max_reconnect_attempts: int = 8,
    ) -> None:
        self._on_transport_state = on_transport_state
        self._on_subscription_state = on_subscription_state
        self._on_tick = on_tick
        self._on_heartbeat_pong = on_heartbeat_pong
        self._on_auth_expired = on_auth_expired
        self._on_packet_rejected = on_packet_rejected
        self._on_subscription_ack = on_subscription_ack
        self._transport_factory = transport_factory or _StdlibTLSWebSocketConnection
        self._logger = logger or logging.getLogger("tradelens.ws_feed")
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._mono_clock = mono_clock or time.monotonic
        self._ws_url = ws_url
        self._heartbeat_interval_sec = max(0.05, float(heartbeat_interval_sec))
        self._reconnect_base_sec = max(0.01, float(reconnect_base_sec))
        self._reconnect_max_sec = max(self._reconnect_base_sec, float(reconnect_max_sec))
        self._max_reconnect_attempts = max(0, int(max_reconnect_attempts))

        self._lock = threading.RLock()
        self._running = False
        self._connection_gen = 0
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._active_conn: Optional[WebSocketTransport] = None

        self._jwt_token = ""
        self._api_key = ""
        self._client_code = ""
        self._feed_token = ""
        self._token_list: List[Dict[str, Any]] = []
        self._baseline_tokens: set[Tuple[int, str]] = set()
        self._mode: int = MODE_QUOTE
        self._pending_corr_id: Optional[str] = None
        self._pending_subscriptions: Dict[str, Dict[str, Any]] = {}
        self._subscribed_tokens: set[Tuple[int, str]] = set()
        self._subscription_confirmed = False

        # Redacted counters / diagnostics
        self._connection_attempts = 0
        self._connection_successes = 0
        self._subscription_requests = 0
        self._subscription_acks = 0
        self._valid_tick_count = 0
        self._decode_error_count = 0
        self._reconnect_attempts = 0
        self._last_disconnect_reason: Optional[str] = None
        self._last_valid_tick_utc: Optional[str] = None
        self._last_heartbeat_pong_utc: Optional[str] = None
        self._auth_expired = False

    @property
    def active_generation(self) -> int:
        with self._lock:
            return self._connection_gen

    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running and self._thread is not None and self._thread.is_alive())

    @staticmethod
    def _count_tokens(token_list: Sequence[Dict[str, Any]]) -> int:
        return sum(len(group.get("tokens") or []) for group in token_list)

    @staticmethod
    def _token_key_set(token_list: Sequence[Dict[str, Any]]) -> set[Tuple[int, str]]:
        keys: set[Tuple[int, str]] = set()
        for group in token_list:
            ex = int(group.get("exchangeType", EXCHANGE_NSE_CM))
            for tok in group.get("tokens") or []:
                clean = str(tok).strip()
                if clean:
                    keys.add((ex, clean))
        return keys

    def start(
        self,
        *,
        jwt_token: str,
        api_key: str,
        client_code: str,
        feed_token: str,
        token_list: List[Dict[str, Any]],
        mode: int = MODE_QUOTE,
    ) -> int:
        """Start (or idempotently reuse) single SmartWebSocket V2 session."""
        if not jwt_token or not api_key or not client_code or not feed_token:
            raise WebSocketAuthError("Missing SmartAPI credentials/tokens for WebSocket V2 startup.")
        total_tokens = self._count_tokens(token_list)
        if total_tokens == 0:
            raise ValueError("WebSocket V2 requires at least one subscription token.")
        if total_tokens > MAX_SUBSCRIPTIONS_PER_SESSION:
            raise ValueError(
                f"Requested {total_tokens} subscriptions exceeds SmartAPI limit of {MAX_SUBSCRIPTIONS_PER_SESSION}."
            )

        with self._lock:
            same_creds = (
                self._jwt_token == jwt_token
                and self._api_key == api_key
                and self._client_code == client_code
                and self._feed_token == feed_token
            )
            if self._running and self._thread is not None and self._thread.is_alive() and same_creds:
                if self._token_list != token_list or self._mode != mode:
                    self._token_list = [dict(g, tokens=list(g.get("tokens") or [])) for g in token_list]
                    self._mode = mode
                    self._subscribed_tokens = self._token_key_set(self._token_list)
                    conn = self._active_conn
                    gen = self._connection_gen
                    if conn is not None:
                        self._send_subscribe_unlocked(conn, self._token_list, mode, gen)
                return self._connection_gen

            # Tear down any previous active connection cleanly without duplicate connections.
            if self._running or self._thread is not None or self._active_conn is not None:
                self._stop_locked(reason="REPLACED_BY_NEW_SESSION", wait=True)

            self._jwt_token = jwt_token
            self._api_key = api_key
            self._client_code = client_code
            self._feed_token = feed_token
            self._token_list = [dict(g, tokens=list(g.get("tokens") or [])) for g in token_list]
            self._mode = mode
            self._subscribed_tokens = self._token_key_set(self._token_list)
            self._baseline_tokens = set(self._subscribed_tokens)
            self._subscription_confirmed = False
            self._auth_expired = False
            self._running = True
            self._stop_event = threading.Event()
            self._connection_gen += 1
            gen = self._connection_gen

            worker = threading.Thread(
                target=self._run_loop,
                args=(gen, self._stop_event),
                name=f"tradelens-ws-v2-{gen}",
                daemon=True,
            )
            self._thread = worker
            worker.start()
            return gen

    def update_subscriptions(self, token_list: List[Dict[str, Any]], mode: Optional[int] = None) -> None:
        """Update active universe subscriptions on the single open connection."""
        total = self._count_tokens(token_list)
        if total == 0 or total > MAX_SUBSCRIPTIONS_PER_SESSION:
            raise ValueError(f"Subscription token count must be in 1..{MAX_SUBSCRIPTIONS_PER_SESSION} (got {total}).")
        with self._lock:
            self._token_list = [dict(g, tokens=list(g.get("tokens") or [])) for g in token_list]
            if mode is not None:
                self._mode = mode
            self._subscribed_tokens = self._token_key_set(self._token_list)
            self._baseline_tokens = set(self._subscribed_tokens)
            conn = self._active_conn
            gen = self._connection_gen
            if self._running and conn is not None:
                self._send_subscribe_unlocked(conn, self._token_list, self._mode, gen)

    def subscribe_tokens(
        self,
        tokens: Sequence[str],
        *,
        exchange_type: int = EXCHANGE_NSE_CM,
        mode: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Incrementally subscribe additional tokens on the single active SmartAPI WebSocket."""
        clean_tokens = [str(t).strip() for t in tokens if str(t).strip()]
        if not clean_tokens:
            return {"added": 0, "correlation_id": None}
        with self._lock:
            if not (self._running and self._active_conn is not None):
                raise WebSocketProtocolError("WebSocket V2 is not connected.")
            ex_int = int(exchange_type)
            merged: List[Dict[str, Any]] = [
                dict(g, tokens=list(g.get("tokens") or []))
                for g in self._token_list
            ]
            target_group = next((g for g in merged if int(g.get("exchangeType", 0)) == ex_int), None)
            if target_group is None:
                target_group = {"exchangeType": ex_int, "tokens": []}
                merged.append(target_group)
            existing_set = {str(t).strip() for t in target_group["tokens"]}
            added: List[str] = []
            for tok in clean_tokens:
                if tok not in existing_set:
                    target_group["tokens"].append(tok)
                    existing_set.add(tok)
                    added.append(tok)
            if not added:
                return {"added": 0, "correlation_id": None}
            total = self._count_tokens(merged)
            if total > MAX_SUBSCRIPTIONS_PER_SESSION:
                raise ValueError(
                    f"Requested {total} subscriptions exceeds SmartAPI limit of {MAX_SUBSCRIPTIONS_PER_SESSION}."
                )
            self._token_list = merged
            self._subscribed_tokens = self._token_key_set(self._token_list)
            use_mode = mode if mode is not None else self._mode
            corr_id = self._send_subscribe_unlocked(
                self._active_conn,
                [{"exchangeType": ex_int, "tokens": added}],
                use_mode,
                self._connection_gen,
            )
            return {"added": len(added), "correlation_id": corr_id}

    def unsubscribe_tokens(
        self,
        tokens: Sequence[str],
        *,
        exchange_type: int = EXCHANGE_NSE_CM,
        mode: Optional[int] = None,
        protected_tokens: Optional[Sequence[str]] = None,
    ) -> int:
        """Unsubscribe non-baseline tokens on the single active SmartAPI WebSocket."""
        protected_set = {str(t).strip() for t in (protected_tokens or []) if str(t).strip()}
        remove_set = {str(t).strip() for t in tokens if str(t).strip()}
        if not remove_set:
            return 0
        with self._lock:
            ex_int = int(exchange_type)
            removed: List[str] = []
            updated: List[Dict[str, Any]] = []
            for g in self._token_list:
                if int(g.get("exchangeType", 0)) == ex_int:
                    kept: List[str] = []
                    for tok in g.get("tokens") or []:
                        tok_s = str(tok).strip()
                        is_baseline = (ex_int, tok_s) in self._baseline_tokens or tok_s in protected_set
                        if tok_s in remove_set and not is_baseline:
                            removed.append(tok_s)
                        else:
                            kept.append(tok_s)
                    if kept:
                        updated.append(dict(g, tokens=kept))
                else:
                    updated.append(dict(g, tokens=list(g.get("tokens") or [])))
            self._token_list = updated
            self._subscribed_tokens = self._token_key_set(self._token_list)
            if removed and self._running and self._active_conn is not None:
                use_mode = mode if mode is not None else self._mode
                payload = {
                    "correlationID": secrets.token_hex(5),
                    "action": ACTION_UNSUBSCRIBE,
                    "params": {
                        "mode": use_mode,
                        "tokenList": [{"exchangeType": ex_int, "tokens": removed}],
                    },
                }
                self._active_conn.send_text(json.dumps(payload))
            return len(removed)

    def _stop_locked(self, reason: str, wait: bool = True) -> None:
        self._running = False
        self._last_disconnect_reason = reason
        self._connection_gen += 1
        self._pending_corr_id = None
        self._pending_subscriptions.clear()
        stop_ev = self._stop_event
        conn = self._active_conn
        self._active_conn = None
        old_thread = self._thread
        self._thread = None

        stop_ev.set()
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if wait and old_thread is not None and old_thread is not threading.current_thread():
            old_thread.join(timeout=2.0)

    def stop(self, reason: str = "STOPPED", wait: bool = True) -> None:
        with self._lock:
            self._stop_locked(reason=reason, wait=wait)
            gen = self._connection_gen
        self._on_transport_state("SOCKET_DISCONNECTED", f"WebSocket feed stopped ({reason}).", gen)

    def _prune_pending_subscriptions_locked(self, now_mono: float, ttl_seconds: float = 30.0) -> None:
        expired = [
            cid
            for cid, entry in self._pending_subscriptions.items()
            if (now_mono - float(entry.get("created_mono", 0.0))) > ttl_seconds
        ]
        for cid in expired:
            self._pending_subscriptions.pop(cid, None)

    def _send_subscribe_unlocked(
        self,
        conn: WebSocketTransport,
        token_list: List[Dict[str, Any]],
        mode: int,
        gen: int,
    ) -> Optional[str]:
        corr_id = secrets.token_hex(5)
        batch_tokens = tuple(
            str(tok).strip()
            for g in token_list
            for tok in (g.get("tokens") or [])
            if str(tok).strip()
        )
        payload = {
            "correlationID": corr_id,
            "action": ACTION_SUBSCRIBE,
            "params": {
                "mode": mode,
                "tokenList": token_list,
            },
        }
        now_m = self._mono_clock()
        with self._lock:
            if gen != self._connection_gen:
                return None
            self._prune_pending_subscriptions_locked(now_m)
            self._pending_corr_id = corr_id
            self._pending_subscriptions[corr_id] = {
                "tokens": batch_tokens,
                "gen": gen,
                "created_mono": now_m,
            }
            self._subscription_confirmed = False
            self._subscription_requests += 1
            count = self._count_tokens(token_list)
        self._on_subscription_state("SUBSCRIBING", count, f"Subscribing {count} instruments (mode={mode}).", gen)
        self._logger.info("SmartAPI WS subscribing %d instruments (corr=%s, mode=%d).", count, corr_id, mode)
        conn.send_text(json.dumps(payload))
        return corr_id

    def _is_current_gen(self, gen: int) -> bool:
        with self._lock:
            return self._running and gen == self._connection_gen

    def _emit_transport(self, state: str, detail: str, gen: int) -> None:
        if gen == self.active_generation:
            self._on_transport_state(state, detail, gen)

    def _handle_text_frame(self, text: str, gen: int) -> bool:
        """Handle pong / ack / auth error text frames. Returns False if auth expired."""
        clean = text.strip()
        if clean.lower() == "pong":
            now_dt = self._clock()
            with self._lock:
                if gen != self._connection_gen:
                    return True
                self._last_heartbeat_pong_utc = now_dt.isoformat()
            if self._on_heartbeat_pong is not None:
                self._on_heartbeat_pong(now_dt, gen)
            return True

        try:
            msg = json.loads(clean)
        except Exception:
            self._logger.debug("SmartAPI WS non-JSON text frame ignored (len=%d).", len(clean))
            return True
        if not isinstance(msg, dict):
            return True

        err_code = str(msg.get("errorCode") or msg.get("errorcode") or "").upper()
        err_msg = str(msg.get("message") or msg.get("error") or "")
        if (
            err_code in {"AG8001", "AG8002", "401", "403"}
            or "invalid token" in err_msg.lower()
            or "unauthorized" in err_msg.lower()
            or "expired" in err_msg.lower()
        ):
            reason = f"WebSocket auth rejected ({err_code or 'TOKEN_INVALID'}): {err_msg or 'expired/invalid token'}"
            with self._lock:
                self._auth_expired = True
                self._last_disconnect_reason = reason
            self._logger.warning("SmartAPI WS auth invalid/expired; halting feed (%s).", err_code or "AUTH_ERROR")
            if self._on_auth_expired is not None:
                self._on_auth_expired(reason, gen)
            return False

        resp_corr = str(msg.get("correlationID") or "").strip()

        # Explicit subscription error response
        if msg.get("status") is False or msg.get("type") == "subscription_error":
            count = self._count_tokens(self._token_list)
            detail = f"Subscription failed: {err_msg or err_code or 'rejected'}"
            matched_tokens: Tuple[str, ...] = ()
            with self._lock:
                self._prune_pending_subscriptions_locked(self._mono_clock())
                if resp_corr:
                    entry = self._pending_subscriptions.pop(resp_corr, None)
                    if entry is None or entry.get("gen") != gen:
                        return True
                    matched_tokens = tuple(entry.get("tokens") or ())
                elif len(self._pending_subscriptions) == 1:
                    sole_cid, entry = next(iter(self._pending_subscriptions.items()))
                    if entry.get("gen") == gen:
                        self._pending_subscriptions.pop(sole_cid, None)
                        resp_corr = sole_cid
                        matched_tokens = tuple(entry.get("tokens") or ())
            self._logger.warning("SmartAPI WS subscription failed: %s", detail)
            if self._on_subscription_ack is not None and resp_corr:
                self._on_subscription_ack(resp_corr, False, matched_tokens, detail, gen)
            self._on_subscription_state("SUBSCRIPTION_FAILED", count, detail, gen)
            return True

        # Explicit subscription acknowledgement JSON (must NOT advance tick freshness!)
        if msg.get("status") is True or msg.get("type") == "subscription_ack" or bool(resp_corr):
            matched_tokens = ()
            with self._lock:
                if gen != self._connection_gen:
                    return True
                self._prune_pending_subscriptions_locked(self._mono_clock())
                if resp_corr:
                    entry = self._pending_subscriptions.pop(resp_corr, None)
                    if entry is None or entry.get("gen") != gen:
                        return True
                    matched_tokens = tuple(entry.get("tokens") or ())
                elif len(self._pending_subscriptions) == 1:
                    sole_cid, entry = next(iter(self._pending_subscriptions.items()))
                    if entry.get("gen") == gen:
                        self._pending_subscriptions.pop(sole_cid, None)
                        resp_corr = sole_cid
                        matched_tokens = tuple(entry.get("tokens") or ())
                self._subscription_confirmed = True
                self._subscription_acks += 1
                count = self._count_tokens(self._token_list)
            self._logger.info("SmartAPI WS subscription acknowledged (%d instruments).", count)
            if self._on_subscription_ack is not None and resp_corr:
                self._on_subscription_ack(resp_corr, True, matched_tokens, None, gen)
            self._on_subscription_state("SUBSCRIBED", count, f"Subscribed {count} instruments via WS V2.", gen)
        return True

    def _run_loop(self, gen: int, stop_event: threading.Event) -> None:
        attempt = 0
        while not stop_event.is_set() and self._is_current_gen(gen):
            state_label = "SOCKET_CONNECTING" if attempt == 0 else "SOCKET_RECONNECTING"
            self._emit_transport(state_label, f"Connecting to Angel One SmartWebSocket V2 (attempt {attempt + 1}).", gen)
            with self._lock:
                if gen != self._connection_gen:
                    return
                self._connection_attempts += 1
                headers = {
                    "Authorization": self._jwt_token,
                    "x-api-key": self._api_key,
                    "x-client-code": self._client_code,
                    "x-feed-token": self._feed_token,
                }
                token_list = list(self._token_list)
                mode = self._mode

            conn: Optional[WebSocketTransport] = None
            try:
                conn = self._transport_factory()
                conn.connect(self._ws_url, headers=headers, timeout=10.0)
                if stop_event.is_set() or not self._is_current_gen(gen):
                    conn.close()
                    return

                with self._lock:
                    self._active_conn = conn
                    self._connection_successes += 1
                attempt = 0
                self._emit_transport("SOCKET_CONNECTED", "Angel One SmartWebSocket V2 connected.", gen)
                self._send_subscribe_unlocked(conn, token_list, mode, gen)

                last_ping_mono = self._mono_clock()
                while not stop_event.is_set() and self._is_current_gen(gen):
                    now_mono = self._mono_clock()
                    if (now_mono - last_ping_mono) >= self._heartbeat_interval_sec:
                        conn.send_text(HEARTBEAT_MESSAGE)
                        last_ping_mono = now_mono

                    frame = conn.recv_frame(timeout=0.5)
                    if frame is None:
                        continue
                    opcode, payload = frame
                    if opcode == 0x8:  # Close frame
                        raise WebSocketProtocolError("WebSocket server sent CLOSE frame.")
                    if opcode == 0xA:  # Control pong
                        now_dt = self._clock()
                        with self._lock:
                            if gen == self._connection_gen:
                                self._last_heartbeat_pong_utc = now_dt.isoformat()
                        if self._on_heartbeat_pong is not None and self._is_current_gen(gen):
                            self._on_heartbeat_pong(now_dt, gen)
                        continue
                    if opcode == 0x1:  # Text frame
                        if not self._handle_text_frame(payload.decode("utf-8", errors="replace"), gen):
                            return
                        continue
                    if opcode == 0x2:  # Binary market-data frame
                        try:
                            pkt = decode_smartapi_binary_packet(payload)
                        except MalformedPacketError as mp_err:
                            with self._lock:
                                if gen != self._connection_gen:
                                    return
                                self._decode_error_count += 1
                            self._logger.warning("Rejected malformed SmartAPI binary packet: %s", mp_err)
                            if self._on_packet_rejected is not None and self._is_current_gen(gen):
                                self._on_packet_rejected(str(mp_err), gen)
                            continue

                        recv_dt = self._clock()
                        confirm_sub = False
                        sub_count = 0
                        with self._lock:
                            if gen != self._connection_gen:
                                return
                            if (
                                not self._subscription_confirmed
                                and (pkt["exchange_type"], pkt["token"]) in self._subscribed_tokens
                            ):
                                self._subscription_confirmed = True
                                self._subscription_acks += 1
                                confirm_sub = True
                                sub_count = len(self._subscribed_tokens)
                            self._valid_tick_count += 1
                            self._last_valid_tick_utc = recv_dt.isoformat()

                        if confirm_sub:
                            self._on_subscription_state(
                                "SUBSCRIBED",
                                sub_count,
                                f"Subscription verified on live stream ({sub_count} instruments).",
                                gen,
                            )
                        self._on_tick(pkt, recv_dt, gen)

            except WebSocketAuthError as auth_err:
                reason = str(auth_err)
                with self._lock:
                    if gen != self._connection_gen:
                        return
                    self._auth_expired = True
                    self._running = False
                    self._last_disconnect_reason = reason
                self._logger.warning("SmartAPI WS authentication failed; stopping reconnect: %s", reason)
                if self._on_auth_expired is not None:
                    self._on_auth_expired(reason, gen)
                return
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                with self._lock:
                    if gen != self._connection_gen:
                        return
                    self._last_disconnect_reason = reason
                self._logger.warning("SmartAPI WS disconnected (gen=%d): %s", gen, reason)
                self._emit_transport("SOCKET_DISCONNECTED", f"WebSocket disconnected ({reason}).", gen)
            finally:
                if conn is not None:
                    with self._lock:
                        if self._active_conn is conn:
                            self._active_conn = None
                    try:
                        conn.close()
                    except Exception:
                        pass

            if stop_event.is_set() or not self._is_current_gen(gen):
                return

            attempt += 1
            if attempt > self._max_reconnect_attempts:
                with self._lock:
                    if gen == self._connection_gen:
                        self._running = False
                        self._last_disconnect_reason = "MAX_RECONNECT_ATTEMPTS_EXCEEDED"
                self._emit_transport(
                    "SOCKET_DISCONNECTED",
                    f"WebSocket stopped after {self._max_reconnect_attempts} reconnect failures.",
                    gen,
                )
                return

            with self._lock:
                if gen != self._connection_gen:
                    return
                self._reconnect_attempts += 1
            delay = min(self._reconnect_max_sec, self._reconnect_base_sec * (2 ** (attempt - 1)))
            self._emit_transport(
                "SOCKET_RECONNECTING",
                f"Reconnecting SmartWebSocket V2 in {delay:.1f}s (attempt {attempt}/{self._max_reconnect_attempts}).",
                gen,
            )
            if stop_event.wait(timeout=delay):
                return

    def get_diagnostics(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._running and self._thread is not None and self._thread.is_alive()),
                "connection_gen": self._connection_gen,
                "connection_attempts": self._connection_attempts,
                "connection_successes": self._connection_successes,
                "subscription_requests": self._subscription_requests,
                "subscription_acks": self._subscription_acks,
                "subscribed_instrument_count": len(self._subscribed_tokens),
                "valid_tick_count": self._valid_tick_count,
                "decode_error_count": self._decode_error_count,
                "reconnect_attempts": self._reconnect_attempts,
                "last_disconnect_reason": self._last_disconnect_reason,
                "last_valid_tick_utc": self._last_valid_tick_utc,
                "last_heartbeat_pong_utc": self._last_heartbeat_pong_utc,
                "auth_expired": self._auth_expired,
            }
