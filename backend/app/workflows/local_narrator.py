"""Local-only Ollama research narrator using Python standard library only ($0 cost).

Calls a loopback Ollama `/api/chat` endpoint (`qwen2.5:1.5b`, `stream=false`,
`temperature=0`) to produce concise plain-English commentary from validated
deterministic briefing facts, without ever modifying deterministic values.
"""

from __future__ import annotations

import ipaddress
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Mapping, Optional, TypedDict

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:1.5b"
DEFAULT_OLLAMA_TIMEOUT_SEC = 20.0
STRUCTURED_SCHEMA_VERSION = "1.0.0"

SYSTEM_PROMPT = (
    "You are a read-only market research narrator for TradeLens AI. "
    "Explain ONLY the structured facts supplied in the user JSON. "
    "Strict rules:\n"
    "1. Never invent numbers, prices, probabilities, or predictions.\n"
    "2. Preserve every 'UNAVAILABLE' value exactly as 'UNAVAILABLE'.\n"
    "3. Never claim an incomplete or invalid report is validated.\n"
    "4. Distinguish supplied facts from brief plain-English interpretation.\n"
    "5. Never make buy/sell trading recommendations or override the market decision.\n"
    "6. Keep the explanation concise (3-5 short sentences or bullet points)."
)

STRUCTURED_SYSTEM_PROMPT = (
    "You are a read-only market research narrator for TradeLens AI. "
    "Return ONLY valid JSON matching this exact schema:\n"
    "{\n"
    '  "schema_version": "1.0.0",\n'
    '  "facts": [{"source_key": "<key>", "value": <exact_value>, "explanation": "<text>"}],\n'
    '  "interpretations": [{"statement": "<text>", "evidence_keys": ["<key>"], "interpretation_type": "REGIME_CONTEXT|SIGNAL_SUMMARY|DATA_QUALITY"}],\n'
    '  "limitations": [{"statement": "<text>", "evidence_keys": ["<key>"]}],\n'
    '  "overall_summary": "<concise summary>"\n'
    "}\n"
    "Strict rules:\n"
    "1. Use ONLY keys from the supplied user JSON as source_key or evidence_keys.\n"
    "2. Copy each fact's value EXACTLY from the supplied JSON; never invent numbers or keys.\n"
    "3. Every interpretation and limitation must include at least one valid evidence_key.\n"
    "4. Preserve every 'UNAVAILABLE' value; never claim an incomplete report is fully validated.\n"
    "5. Never make buy/sell trading recommendations or probability predictions."
)


class StructuredFact(TypedDict):
    source_key: str
    value: Any
    explanation: str


class StructuredInterpretation(TypedDict):
    statement: str
    evidence_keys: List[str]
    interpretation_type: str


class StructuredLimitation(TypedDict):
    statement: str
    evidence_keys: List[str]


class StructuredNarrativePayload(TypedDict):
    schema_version: str
    facts: List[StructuredFact]
    interpretations: List[StructuredInterpretation]
    limitations: List[StructuredLimitation]
    overall_summary: str


class NarrationResult(TypedDict, total=False):
    """Structured result returned by LocalResearchNarrator."""

    narration_status: str
    narrative: Optional[str]
    structured_narrative: Optional[Dict[str, Any]]
    model: str
    latency_ms: Optional[float]
    error: Optional[str]


def _is_loopback_url(url: str) -> bool:
    """Return True only when URL uses http(s) and targets a loopback host."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def extract_authoritative_sources(briefing: Dict[str, Any]) -> Dict[str, Any]:
    """Return the flat map of allowed source keys and their authoritative values."""
    src = briefing.get("source_values") or {}
    return {
        "session_date": briefing.get("session_date", "UNAVAILABLE"),
        "workflow_status": briefing.get("workflow_status", "UNAVAILABLE"),
        "eod_validation_status": briefing.get("eod_validation_status", "UNAVAILABLE"),
        "nifty_regime": src.get("nifty_regime", "UNAVAILABLE"),
        "market_decision": src.get("market_decision", "UNAVAILABLE"),
        "accepted_signals_count": src.get("accepted_signals_count", "UNAVAILABLE"),
        "rejected_signals_count": src.get("rejected_signals_count", "UNAVAILABLE"),
        "report_strategy_hash": src.get("report_strategy_hash", "UNAVAILABLE"),
        "provenance_status": briefing.get("provenance_status", "UNAVAILABLE"),
        "missing_fields": list(briefing.get("missing_fields") or []),
    }


def build_minimal_narration_payload(briefing: Dict[str, Any]) -> Dict[str, Any]:
    """Extract only safe, minimal briefing facts for the model context."""
    src = briefing.get("source_values") or {}
    return {
        "session_date": briefing.get("session_date", "UNAVAILABLE"),
        "workflow_status": briefing.get("workflow_status", "UNAVAILABLE"),
        "eod_validation_status": briefing.get("eod_validation_status", "UNAVAILABLE"),
        "source_values": {
            "nifty_regime": src.get("nifty_regime", "UNAVAILABLE"),
            "market_decision": src.get("market_decision", "UNAVAILABLE"),
            "accepted_signals_count": src.get("accepted_signals_count", "UNAVAILABLE"),
            "rejected_signals_count": src.get("rejected_signals_count", "UNAVAILABLE"),
            "report_strategy_hash": src.get("report_strategy_hash", "UNAVAILABLE"),
        },
        "provenance_status": briefing.get("provenance_status", "UNAVAILABLE"),
        "missing_fields": list(briefing.get("missing_fields") or []),
    }


class LocalResearchNarrator:
    """Stdlib-only client for local loopback Ollama `/api/chat` narration."""

    def __init__(
        self,
        *,
        enabled: Optional[bool] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout_sec: Optional[float] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        env = environ if environ is not None else os.environ
        if enabled is None:
            raw_en = str(env.get("TRADELENS_OLLAMA_ENABLED", "0")).strip().lower()
            self.enabled = raw_en in ("1", "true", "yes", "on")
        else:
            self.enabled = bool(enabled)

        self.base_url = (base_url or env.get("TRADELENS_OLLAMA_URL") or DEFAULT_OLLAMA_URL).strip().rstrip("/")
        self.model = (model or env.get("TRADELENS_OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip()

        raw_timeout = timeout_sec if timeout_sec is not None else env.get("TRADELENS_OLLAMA_TIMEOUT_SEC", DEFAULT_OLLAMA_TIMEOUT_SEC)
        try:
            t_val = float(raw_timeout)
        except (TypeError, ValueError):
            t_val = DEFAULT_OLLAMA_TIMEOUT_SEC
        self.timeout_sec = max(1.0, min(60.0, t_val))

    def _invoke_ollama(
        self,
        *,
        system_prompt: str,
        user_payload: Dict[str, Any],
        response_format: Optional[str] = None,
    ) -> NarrationResult:
        if not self.enabled:
            return {
                "narration_status": "DISABLED",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": None,
                "error": None,
            }

        if not _is_loopback_url(self.base_url):
            return {
                "narration_status": "REJECTED_CONFIG",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": None,
                "error": f"Non-loopback Ollama endpoint rejected: {self.base_url}",
            }

        body_obj: Dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, indent=2)},
            ],
        }
        if response_format:
            body_obj["format"] = response_format

        req = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(body_obj).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                raw_bytes = resp.read()
        except TimeoutError as exc:
            return {
                "narration_status": "TIMEOUT",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 2),
                "error": f"Ollama request timed out after {self.timeout_sec}s: {exc}",
            }
        except urllib.error.URLError as exc:
            reason_str = str(exc.reason)
            is_timeout = isinstance(exc.reason, TimeoutError) or "timed out" in reason_str.lower()
            return {
                "narration_status": "TIMEOUT" if is_timeout else "UNAVAILABLE",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 2),
                "error": f"Ollama endpoint unreachable: {reason_str}",
            }
        except Exception as exc:
            return {
                "narration_status": "UNAVAILABLE",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 2),
                "error": f"Unexpected Ollama error: {exc}",
            }

        latency_ms = round((time.monotonic() - started) * 1000.0, 2)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            return {
                "narration_status": "INVALID_RESPONSE",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": latency_ms,
                "error": f"Invalid JSON from Ollama: {exc}",
            }

        if not isinstance(parsed, dict):
            return {
                "narration_status": "INVALID_RESPONSE",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": latency_ms,
                "error": "Malformed Ollama response: expected JSON object.",
            }

        msg = parsed.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            return {
                "narration_status": "INVALID_RESPONSE",
                "narrative": None,
                "structured_narrative": None,
                "model": self.model,
                "latency_ms": latency_ms,
                "error": "Empty or missing message.content in Ollama response.",
            }

        return {
            "narration_status": "GENERATED",
            "narrative": content.strip(),
            "structured_narrative": None,
            "model": self.model,
            "latency_ms": latency_ms,
            "error": None,
        }

    def narrate(self, briefing: Dict[str, Any]) -> NarrationResult:
        """Generate optional plain-English commentary for a validated briefing."""
        return self._invoke_ollama(
            system_prompt=SYSTEM_PROMPT,
            user_payload=build_minimal_narration_payload(briefing),
            response_format=None,
        )

    def narrate_structured(self, briefing: Dict[str, Any]) -> NarrationResult:
        """Generate evidence-linked JSON commentary using Ollama JSON mode."""
        res = self._invoke_ollama(
            system_prompt=STRUCTURED_SYSTEM_PROMPT,
            user_payload=extract_authoritative_sources(briefing),
            response_format="json",
        )
        if res["narration_status"] != "GENERATED" or not res.get("narrative"):
            return res

        try:
            parsed_struct = json.loads(res["narrative"] or "")
        except Exception as exc:
            return {
                "narration_status": "INVALID_RESPONSE",
                "narrative": None,
                "structured_narrative": None,
                "model": res["model"],
                "latency_ms": res["latency_ms"],
                "error": f"Structured narration content is not valid JSON: {exc}",
            }

        if not isinstance(parsed_struct, dict):
            return {
                "narration_status": "INVALID_RESPONSE",
                "narrative": None,
                "structured_narrative": None,
                "model": res["model"],
                "latency_ms": res["latency_ms"],
                "error": "Structured narration JSON must be an object.",
            }

        summary = parsed_struct.get("overall_summary")
        return {
            "narration_status": "GENERATED",
            "narrative": summary.strip() if isinstance(summary, str) and summary.strip() else res["narrative"],
            "structured_narrative": parsed_struct,
            "model": res["model"],
            "latency_ms": res["latency_ms"],
            "error": None,
        }
