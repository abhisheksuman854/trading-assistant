"""
TradeLens AI - Derivatives & Options Intelligence Engine
Black-Scholes pricing, Option Greeks (Delta, Gamma, Theta, Vega),
Strike selection (ATM, ITM, OTM), Open Interest buildup classification, and Payoff matrix.
"""
from typing import Dict, List, Any, Optional, Tuple
from datetime import datetime
import math
from app.data.base import DataStatus, verify_provenance_seal


PROVENANCE_EXCHANGE_OBSERVED = "EXCHANGE_OBSERVED"
PROVENANCE_BROKER_QUOTE = "BROKER_QUOTE"
PROVENANCE_SIMULATED = DataStatus.SIMULATED
PROVENANCE_HISTORICAL = DataStatus.HISTORICAL
PROVENANCE_CALCULATED = "CALCULATED"
PROVENANCE_UNAVAILABLE = DataStatus.UNAVAILABLE


def _finite_number_or_none(value: Any) -> Optional[float]:
    """Return finite float value or None, rejecting bools, NaN, and +/-Inf."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            num = float(cleaned)
        except ValueError:
            return None
    elif isinstance(value, (int, float)):
        num = float(value)
    else:
        return None
    return num if math.isfinite(num) else None


def _valid_positive_price(value: Any) -> Optional[float]:
    """Return rounded positive finite price or None (rejects bool, <=0, NaN, Inf)."""
    num = _finite_number_or_none(value)
    if num is None or num <= 0.0:
        return None
    return round(num, 2)


def _normalize_option_provenance(
    raw_provenance: Optional[str],
    row_data: Optional[Dict[str, Any]] = None,
    default_provenance: str = PROVENANCE_UNAVAILABLE,
    trusted_source: Any = None,
    expected_symbol: Optional[str] = None,
    expected_record: Any = None,
) -> str:
    """
    Resolve option quote provenance along a strict trust boundary:
    - Provider adapters or explicitly trusted seals/callers establish chain identity.
    - Seals are verified against expected symbol and originating record identity.
    - A plain row dictionary can NEVER upgrade or self-certify as EXCHANGE_OBSERVED or BROKER_QUOTE
      when the chain/caller source is unknown (UNAVAILABLE).
    - Conflicting row-level and chain-level claims resolve safely to UNAVAILABLE.
    - Explicit row-level downgrades to UNAVAILABLE / CALCULATED are honored.
    """
    trusted_chain_prov: Optional[str] = None
    if trusted_source is not None:
        sealed = verify_provenance_seal(
            trusted_source,
            expected_symbol=expected_symbol,
            expected_record=expected_record,
        )
        if sealed is None:
            return PROVENANCE_UNAVAILABLE
        trusted_chain_prov = _map_provenance_token(sealed, fallback=PROVENANCE_UNAVAILABLE)
        if isinstance(raw_provenance, str) and raw_provenance.strip():
            raw_mapped = _map_provenance_token(raw_provenance, fallback=PROVENANCE_UNAVAILABLE)
            if raw_mapped != trusted_chain_prov:
                return PROVENANCE_UNAVAILABLE
    elif isinstance(raw_provenance, str) and raw_provenance.strip():
        trusted_chain_prov = _map_provenance_token(raw_provenance, fallback=PROVENANCE_UNAVAILABLE)

    chain_identity = (
        trusted_chain_prov
        if trusted_chain_prov is not None
        else _map_provenance_token(default_provenance, fallback=PROVENANCE_UNAVAILABLE)
    )
    if chain_identity is None:
        chain_identity = PROVENANCE_UNAVAILABLE

    if not isinstance(row_data, dict):
        return chain_identity

    # Extract any row-level claim/attribution
    raw_row_claims: List[str] = []
    for field in ("provenance", "quote_provenance", "provider", "provider_name", "source"):
        val = row_data.get(field)
        if isinstance(val, str) and val.strip():
            raw_row_claims.append(val)

    if not raw_row_claims:
        return chain_identity

    # If chain identity itself is unknown/UNAVAILABLE, untrusted row claims cannot self-certify
    if chain_identity == PROVENANCE_UNAVAILABLE:
        # Downgrade/synthetic/historical flags are harmless only as non-live markers; never broker/exchange
        for claim in raw_row_claims:
            mapped = _map_provenance_token(claim, fallback=PROVENANCE_UNAVAILABLE)
            if mapped in {PROVENANCE_SIMULATED, PROVENANCE_HISTORICAL}:
                return mapped
        return PROVENANCE_UNAVAILABLE

    # Conflicting or differing row claims against a known trusted chain resolve safely to UNAVAILABLE
    # except explicit UNAVAILABLE/CALCULATED downgrade.
    for claim in raw_row_claims:
        mapped = _map_provenance_token(claim, fallback=None)
        if mapped is None:
            return PROVENANCE_UNAVAILABLE
        if mapped in {PROVENANCE_UNAVAILABLE, PROVENANCE_CALCULATED}:
            return PROVENANCE_UNAVAILABLE
        if mapped != chain_identity:
            return PROVENANCE_UNAVAILABLE
    return chain_identity


def _map_provenance_token(cand: Any, fallback: Optional[str] = PROVENANCE_UNAVAILABLE) -> Optional[str]:
    if not isinstance(cand, str):
        return fallback
    token = cand.strip().upper()
    if not token:
        return fallback
    if token in {"EXCHANGE_OBSERVED", "OFFICIAL_EXCHANGE", "NSE_EXCHANGE", "NSE_OFFICIAL", "PUBLIC_NSE_EOD"}:
        return PROVENANCE_EXCHANGE_OBSERVED
    if token in {"SIMULATED", "SAMPLE", "SYNTHETIC", "SAMPLE_UNIVERSE"}:
        return PROVENANCE_SIMULATED
    if token in {"HISTORICAL", "YAHOO", "YAHOO_FINANCE", "YFINANCE"}:
        return PROVENANCE_HISTORICAL
    if token in {"BROKER_QUOTE", "BROKER", "ANGEL_ONE", "ANGEL_ONE_SMARTAPI", "VERIFIED_BROKER", "BROKER_FEED"}:
        return PROVENANCE_BROKER_QUOTE
    if token == PROVENANCE_CALCULATED:
        return PROVENANCE_CALCULATED
    if token in {"UNAVAILABLE", "UNKNOWN"}:
        return PROVENANCE_UNAVAILABLE
    return fallback


def standard_normal_cdf(x: float) -> float:
    """Cumulative distribution function for standard normal distribution using math.erf."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def standard_normal_pdf(x: float) -> float:
    """Probability density function for standard normal distribution."""
    return (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * x * x)


def calculate_black_scholes_greeks(
    spot: float,
    strike: float,
    time_to_expiry_years: float,
    risk_free_rate: float = 0.065, # Approx RBI repo rate 6.5%
    volatility: float = 0.20,
    option_type: str = "CE"
) -> Dict[str, float]:
    """
    Computes theoretical option price and all four first/second order Greeks.
    time_to_expiry_years: e.g. 7 days / 365 = 0.01917
    """
    if time_to_expiry_years <= 0 or volatility <= 0 or spot <= 0 or strike <= 0:
        intrinsic = max(0.0, spot - strike) if option_type.upper() == "CE" else max(0.0, strike - spot)
        return {
            "theoretical_price": round(intrinsic, 2),
            "delta": 1.0 if (option_type == "CE" and spot > strike) else (-1.0 if (option_type == "PE" and spot < strike) else 0.0),
            "gamma": 0.0,
            "theta_daily": 0.0,
            "vega": 0.0
        }
        
    sqrt_t = math.sqrt(time_to_expiry_years)
    d1 = (math.log(spot / strike) + (risk_free_rate + 0.5 * volatility * volatility) * time_to_expiry_years) / (volatility * sqrt_t)
    d2 = d1 - volatility * sqrt_t
    
    pdf_d1 = standard_normal_pdf(d1)
    
    if option_type.upper() == "CE":
        price = spot * standard_normal_cdf(d1) - strike * math.exp(-risk_free_rate * time_to_expiry_years) * standard_normal_cdf(d2)
        delta = standard_normal_cdf(d1)
        theta_annual = -(spot * pdf_d1 * volatility) / (2.0 * sqrt_t) - risk_free_rate * strike * math.exp(-risk_free_rate * time_to_expiry_years) * standard_normal_cdf(d2)
    else:
        price = strike * math.exp(-risk_free_rate * time_to_expiry_years) * standard_normal_cdf(-d2) - spot * standard_normal_cdf(-d1)
        delta = standard_normal_cdf(d1) - 1.0
        theta_annual = -(spot * pdf_d1 * volatility) / (2.0 * sqrt_t) + risk_free_rate * strike * math.exp(-risk_free_rate * time_to_expiry_years) * standard_normal_cdf(-d2)
        
    gamma = pdf_d1 / (spot * volatility * sqrt_t)
    vega = spot * sqrt_t * pdf_d1 / 100.0 # Per 1% change in IV
    theta_daily = theta_annual / 365.0
    
    return {
        "theoretical_price": round(max(0.05, price), 2),
        "delta": round(delta, 3),
        "gamma": round(gamma, 5),
        "theta_daily": round(theta_daily, 2),
        "vega": round(vega, 2)
    }


def classify_oi_buildup(price_change_pct: float, oi_change_pct: float) -> str:
    """Classifies F&O position structure based on Price and Open Interest movements."""
    if price_change_pct > 0 and oi_change_pct > 0:
        return "Long Buildup (Bullish Aggression)"
    elif price_change_pct > 0 and oi_change_pct < 0:
        return "Short Covering (Bullish Momentum)"
    elif price_change_pct < 0 and oi_change_pct > 0:
        return "Short Buildup (Bearish Pressure)"
    elif price_change_pct < 0 and oi_change_pct < 0:
        return "Long Unwinding (Bearish Exhaustion)"
    return "Neutral / Indecisive"


def get_strike_step(spot: float, symbol: Optional[str] = None) -> float:
    """
    Returns standard NSE strike interval step size based on instrument and price tier.
    NIFTY 50 and FINNIFTY options trade with 50-point strike intervals.
    BANKNIFTY options trade with 100-point strike intervals.
    MIDCPNIFTY options trade with 25-point strike intervals.
    """
    sym = (symbol or "").strip().upper()
    if "BANKNIFTY" in sym or "NIFTY BANK" in sym:
        return 100.0
    elif "MIDCPNIFTY" in sym or "NIFTY MID SELECT" in sym:
        return 25.0
    elif "NIFTY" in sym or "FINNIFTY" in sym:
        return 50.0
        
    # Equities:
    if spot >= 5000:
        return 50.0
    elif spot >= 2500:
        return 20.0
    elif spot >= 1000:
        return 20.0
    elif spot >= 500:
        return 10.0
    elif spot >= 200:
        return 5.0
    else:
        return 2.5


def verify_option_contract_tradability(
    contract_info: Dict[str, Any],
    min_oi: int = 50000,
    min_volume: int = 5000,
    max_spread_pct: float = 4.0,
    max_quote_age_seconds: int = 180,
    current_dt: Optional[datetime] = None
) -> Dict[str, Any]:
    """
    Validates option contract tradability:
    1. Contract pricing and counterparty presence (bid/ask).
    2. Bid-Ask spread percentage (execution friction).
    3. Minimum open interest and daily volume.
    4. Quote freshness (detects stale prices during market hours).
    Returns strict tradability classification and rejection reasons.
    """
    rejection_reasons = []
    warnings = []
    
    ltp = _valid_positive_price(contract_info.get("ltp"))
    bid = _finite_number_or_none(contract_info.get("bid"))
    ask = _finite_number_or_none(contract_info.get("ask"))
    oi = _finite_number_or_none(contract_info.get("oi"))
    volume = _finite_number_or_none(contract_info.get("volume"))
    last_trade_time = contract_info.get("last_trade_time")
    
    # 1. Price check
    if ltp is None:
        return {
            "is_tradable": False,
            "tradability_status": "UNAVAILABLE",
            "bid": None,
            "ask": None,
            "bid_ask_spread": None,
            "spread_pct": None,
            "liquidity_status": "UNAVAILABLE",
            "quote_freshness": "UNAVAILABLE",
            "rejection_reasons": ["No active trade price or quote available from broker."]
        }
        
    # 2. Bid-Ask Spread check
    spread = None
    spread_pct = None
    bid_ask_status = "UNKNOWN"
    
    if bid is not None and ask is not None:
        if bid > ask:
            rejection_reasons.append(f"Crossed bid/ask anomaly: Bid price (₹{bid}) > Ask price (₹{ask}). Corrupted quote feed.")
            bid_ask_status = "CROSSED_ORDERBOOK_ANOMALY"
        elif bid <= 0 or ask <= 0:
            rejection_reasons.append("Zero bid or ask counterparty quotes available (Illiquid book).")
            bid_ask_status = "NO_COUNTERPARTY_LIQUIDITY"
        else:
            spread = round(ask - bid, 2)
            spread_pct = round((spread / max(0.05, ltp)) * 100.0, 2)
            if spread_pct > max_spread_pct:
                rejection_reasons.append(
                    f"Excessive bid-ask spread: {spread_pct}% (₹{spread}) exceeds threshold ({max_spread_pct}%). Execution friction will destroy edge."
                )
                bid_ask_status = "WIDE_SPREAD_EXCESSIVE_FRICTION"
            elif spread_pct > (max_spread_pct / 2.0):
                warnings.append(f"Moderate spread: {spread_pct}%. Use limit orders only.")
                bid_ask_status = "MODERATE_SPREAD"
            else:
                bid_ask_status = "TIGHT_SPREAD_OPTIMAL"
    else:
        bid_ask_status = "BID_ASK_DATA_MISSING"
        warnings.append("Bid/Ask depth unavailable; monitor order book liquidity.")

    # 3. Liquidity check (OI & Volume)
    liquidity_status = "LIQUID"
    if oi is None:
        warnings.append("Open Interest metric is missing from broker feed.")
    elif min_oi is not None and oi < min_oi:
        warnings.append(f"Open Interest ({oi:,}) is below institutional threshold ({min_oi:,}).")
        liquidity_status = "MARGINAL_OI"

    if volume is None:
        warnings.append("Traded volume metric is missing from broker feed.")
    elif min_volume is not None and volume < min_volume:
        warnings.append(f"Session volume ({volume:,}) is below threshold ({min_volume:,}).")
        liquidity_status = "LOW_VOLUME"

    if (oi is not None and oi == 0) and (volume is not None and volume == 0):
        rejection_reasons.append("Zero open interest and zero session volume on contract.")
        liquidity_status = "ILLIQUID_GHOST_STRIKE"

    # 4. Quote Freshness check
    quote_freshness = "NOT_ASSESSED"
    if last_trade_time:
        try:
            # Parse timestamp if ISO or string format
            if isinstance(last_trade_time, str):
                ts = datetime.fromisoformat(last_trade_time.replace("Z", "+00:00"))
            else:
                ts = last_trade_time
            now = current_dt or datetime.now(ts.tzinfo)
            age_sec = (now - ts).total_seconds()
            if age_sec > max_quote_age_seconds:
                rejection_reasons.append(f"Stale quote: last trade occurred {int(age_sec)}s ago. Slippage risk high.")
                quote_freshness = "STALE_QUOTE"
            else:
                quote_freshness = "FRESH_LIVE_QUOTE"
        except Exception:
            quote_freshness = "PARSE_ERROR"

    is_tradable = len(rejection_reasons) == 0
    if not is_tradable:
        tradability_status = "UNTRADABLE_ILLIQUID"
    elif len(warnings) > 0:
        tradability_status = "TRADABLE_CAUTION"
    else:
        tradability_status = "TRADABLE_LIQUID"

    return {
        "is_tradable": is_tradable,
        "tradability_status": tradability_status,
        "bid": bid,
        "ask": ask,
        "bid_ask_spread": spread,
        "spread_pct": spread_pct,
        "bid_ask_status": bid_ask_status,
        "liquidity_status": liquidity_status,
        "quote_freshness": quote_freshness,
        "rejection_reasons": rejection_reasons,
        "warnings": warnings
    }


def evaluate_option_chain_for_underlying(
    spot_price: float,
    lot_size: int,
    available_strikes: Optional[List[float]] = None,
    chain_data: Optional[Dict[float, Dict[str, Any]]] = None,
    days_to_expiry: int = 7,
    expected_direction: str = "BULLISH",
    symbol: Optional[str] = None,
    chain_provenance: Optional[str] = None,
    trusted_source: Any = None,
    source_record: Any = None,
) -> Dict[str, Any]:
    """
    Selects verified ITM, ATM, and OTM strikes, calculates Greeks, payoffs, and PCR.
    Does NOT fabricate simulated OI or volume if option chain data is unavailable,
    and distinguishes observed market/broker/simulated quotes from theoretical calculations.
    """
    step = get_strike_step(spot_price, symbol=symbol)
    chain_data = chain_data or {}
    bound_record = source_record if source_record is not None else (chain_data if chain_data else None)
    chain_default_provenance = _normalize_option_provenance(
        chain_provenance,
        None,
        PROVENANCE_UNAVAILABLE,
        trusted_source=trusted_source,
        expected_symbol=symbol,
        expected_record=bound_record,
    )
    
    # Calculate pure ATM strike rounded to step
    raw_atm = round(spot_price / step) * step
    
    # If available_strikes is provided, snap to verified tradable contracts
    if available_strikes:
        sorted_strikes = sorted(available_strikes)
        atm_strike = min(sorted_strikes, key=lambda x: abs(x - raw_atm))
        atm_idx = sorted_strikes.index(atm_strike)
        if expected_direction == "BULLISH":
            itm_strike = sorted_strikes[max(0, atm_idx - 1)]
            otm_strike = sorted_strikes[min(len(sorted_strikes) - 1, atm_idx + 1)]
            target_option_type = "CE"
        else:
            itm_strike = sorted_strikes[min(len(sorted_strikes) - 1, atm_idx + 1)]
            otm_strike = sorted_strikes[max(0, atm_idx - 1)]
            target_option_type = "PE"
    else:
        atm_strike = raw_atm
        if expected_direction == "BULLISH":
            itm_strike = atm_strike - step
            otm_strike = atm_strike + step
            target_option_type = "CE"
        else:
            itm_strike = atm_strike + step
            otm_strike = atm_strike - step
            target_option_type = "PE"
        
    t_years = max(1, days_to_expiry) / 365.0
    
    # PCR Calculation from independently valid finite OI metrics (does not establish live LTP status)
    valid_pe_ois = [
        v for m in chain_data.values() if isinstance(m, dict)
        for v in [_finite_number_or_none(m.get("pe_oi"))]
        if v is not None and v > 0
    ]
    valid_ce_ois = [
        v for m in chain_data.values() if isinstance(m, dict)
        for v in [_finite_number_or_none(m.get("ce_oi"))]
        if v is not None and v > 0
    ]
    has_oi_data = bool(valid_pe_ois or valid_ce_ois)
    if has_oi_data:
        total_pe_oi = sum(valid_pe_ois)
        total_ce_oi = sum(valid_ce_ois)
        pcr = round(total_pe_oi / max(1.0, total_ce_oi), 2)
        pcr_sentiment = (
            "Bullish / Oversold" if (pcr and pcr < 0.75)
            else ("Bearish / Overbought" if (pcr and pcr > 1.35) else "Neutral")
        )
        oi_top_provenance = chain_default_provenance
    else:
        pcr = None
        pcr_sentiment = "UNAVAILABLE"
        oi_top_provenance = PROVENANCE_UNAVAILABLE
        
    candidates = [
        {"role": "ITM (Higher Delta / Low Decay)", "strike": itm_strike, "base_iv": 0.17},
        {"role": "ATM (Balanced Delta / High Volume)", "strike": atm_strike, "base_iv": 0.18},
        {"role": "OTM (Higher Leverage / High Decay)", "strike": otm_strike, "base_iv": 0.19}
    ]
    
    strike_comparisons = []
    
    for cand in candidates:
        s = cand["strike"]
        raw_s_data = chain_data.get(s)
        data_s = raw_s_data if isinstance(raw_s_data, dict) else {}
        opt_key = "ce" if target_option_type == "CE" else "pe"
        raw_iv = _finite_number_or_none(data_s.get(f"{opt_key}_iv"))
        iv = raw_iv if (raw_iv is not None and raw_iv > 0) else cand["base_iv"]
        
        greeks = calculate_black_scholes_greeks(
            spot=spot_price,
            strike=s,
            time_to_expiry_years=t_years,
            volatility=iv,
            option_type=target_option_type
        )
        
        # Strict validation: positive finite non-boolean observed LTP required
        obs_ltp = _valid_positive_price(data_s.get(f"{opt_key}_ltp"))
        is_observed_quote = obs_ltp is not None
        row_source_provenance = (
            _normalize_option_provenance(
                chain_provenance,
                data_s,
                chain_default_provenance,
                trusted_source=trusted_source,
                expected_symbol=symbol,
                expected_record=bound_record,
            )
            if is_observed_quote
            else PROVENANCE_UNAVAILABLE
        )

        model_price = round(float(greeks["theoretical_price"]), 2)
        model_cap = round(model_price * lot_size, 2)
        model_breakeven = round(s + model_price, 2) if target_option_type == "CE" else round(s - model_price, 2)
        oi = _finite_number_or_none(data_s.get(f"{opt_key}_oi"))
        if oi is not None and oi < 0:
            oi = None
        oi_chg = _finite_number_or_none(data_s.get(f"{opt_key}_oi_chg_pct"))
        vol = _finite_number_or_none(data_s.get(f"{opt_key}_vol"))
        if vol is not None and vol < 0:
            vol = None
        has_row_oi = (oi is not None) or (oi_chg is not None) or (vol is not None)
        row_oi_provenance = (
            _normalize_option_provenance(
                chain_provenance,
                data_s,
                chain_default_provenance,
                trusted_source=trusted_source,
                expected_symbol=symbol,
                expected_record=bound_record,
            )
            if has_row_oi
            else PROVENANCE_UNAVAILABLE
        )

        contract_quote = {
            "ltp": obs_ltp,
            "bid": data_s.get(f"{opt_key}_bid"),
            "ask": data_s.get(f"{opt_key}_ask"),
            "oi": oi,
            "volume": vol,
            "last_trade_time": data_s.get(f"{opt_key}_last_trade_time")
        }
        tradability = verify_option_contract_tradability(contract_quote) if is_observed_quote else {
            "is_tradable": False,
            "tradability_status": "UNAVAILABLE",
            "bid": None,
            "ask": None,
            "bid_ask_spread": None,
            "spread_pct": None,
            "bid_ask_status": "DATA_UNAVAILABLE",
            "liquidity_status": "UNAVAILABLE",
            "quote_freshness": "UNAVAILABLE",
            "rejection_reasons": ["Valid observed option quote unavailable."],
            "warnings": []
        }

        total_premium_invested = round(obs_ltp * lot_size, 2) if is_observed_quote else None
        break_even = (
            (round(s + obs_ltp, 2) if target_option_type == "CE" else round(s - obs_ltp, 2))
            if is_observed_quote
            else None
        )
        if not is_observed_quote or row_source_provenance == PROVENANCE_UNAVAILABLE:
            row_data_status = DataStatus.UNAVAILABLE
            row_quote_model_status = (
                "UNVERIFIED_SOURCE_UNAVAILABLE"
                if is_observed_quote
                else "THEORETICAL_MODEL_ESTIMATE_ONLY"
            )
            row_tradable = False
            if is_observed_quote and row_source_provenance == PROVENANCE_UNAVAILABLE:
                # Unknown/unverified source cannot establish an observed market quote
                obs_ltp = None
                total_premium_invested = None
                break_even = None
                is_observed_quote = False
        elif row_source_provenance == PROVENANCE_HISTORICAL:
            row_data_status = DataStatus.HISTORICAL
            row_quote_model_status = "HISTORICAL_QUOTE_NOT_LIVE"
            row_tradable = False
        elif row_source_provenance == PROVENANCE_SIMULATED:
            row_data_status = DataStatus.SIMULATED
            row_quote_model_status = "SIMULATED_QUOTE"
            row_tradable = False
        else:
            row_data_status = DataStatus.LIVE
            row_quote_model_status = "OBSERVED_MARKET_QUOTE"
            row_tradable = tradability["is_tradable"]

        strike_comparisons.append({
            "role": cand["role"],
            "strike": s,
            "type": target_option_type,
            "ltp": obs_ltp,
            "lot_size": lot_size,
            "capital_required": total_premium_invested,
            "break_even": break_even,
            "theoretical_price": model_price,
            "theoretical_capital_estimate": model_cap,
            "theoretical_break_even_estimate": model_breakeven,
            "provenance": row_source_provenance,
            "theoretical_provenance": PROVENANCE_CALCULATED,
            "oi_provenance": row_oi_provenance,
            "is_theoretical_only": not is_observed_quote,
            "quote_model_status": row_quote_model_status,
            "oi": int(oi) if (oi is not None and float(oi).is_integer()) else oi,
            "oi_change_pct": oi_chg,
            "volume": int(vol) if (vol is not None and float(vol).is_integer()) else vol,
            "data_status": row_data_status,
            "is_tradable": row_tradable,
            "tradability_status": tradability["tradability_status"],
            "bid": tradability["bid"],
            "ask": tradability["ask"],
            "bid_ask_spread": tradability["bid_ask_spread"],
            "spread_pct": tradability["spread_pct"],
            "liquidity_status": tradability["liquidity_status"],
            "quote_freshness": tradability["quote_freshness"],
            "tradability_rejection_reasons": tradability["rejection_reasons"],
            "iv_pct": round(iv * 100, 1),
            "delta": greeks["delta"],
            "gamma": greeks["gamma"],
            "theta_daily": greeks["theta_daily"],
            "max_risk": total_premium_invested,
            "suitability_note": (
                (
                    "Ideal for directional holding with minimal time decay" if cand["role"].startswith("ITM")
                    else ("Recommended strike: optimal liquidity & delta sensitivity (~0.50)" if cand["role"].startswith("ATM")
                          else "High risk of expiring worthless if momentum stalls")
                )
                if is_observed_quote
                else "Theoretical Black-Scholes model estimate only; actual option quote unavailable."
            )
        })
        
    alerts = []
    if has_oi_data:
        for s, metrics in chain_data.items():
            if not isinstance(metrics, dict):
                continue
            ce_chg = _finite_number_or_none(metrics.get("ce_oi_chg_pct"))
            pe_chg = _finite_number_or_none(metrics.get("pe_oi_chg_pct"))
            if ce_chg is not None and ce_chg > 35:
                alerts.append(f"Heavy Call Writing at {s} CE (+{ce_chg}% OI): Resistance capping upside")
            if pe_chg is not None and pe_chg > 35:
                alerts.append(f"Heavy Put Writing at {s} PE (+{pe_chg}% OI): Strong support floor established")

    atm_row = next((r for r in strike_comparisons if r["strike"] == atm_strike), None)
    observed_rows = [
        r for r in strike_comparisons
        if not r["is_theoretical_only"] and r["provenance"] != PROVENANCE_UNAVAILABLE
    ]
    has_observed_ltp = len(observed_rows) > 0
    atm_provenance = atm_row["provenance"] if atm_row else PROVENANCE_UNAVAILABLE
    atm_has_verified_executable_ltp = bool(
        atm_row
        and not atm_row["is_theoretical_only"]
        and atm_provenance in {PROVENANCE_BROKER_QUOTE, PROVENANCE_EXCHANGE_OBSERVED}
    )

    if atm_has_verified_executable_ltp:
        top_provenance = atm_provenance
        top_chain_status = "LIVE"
        top_price_source = (
            "OFFICIAL_EXCHANGE_QUOTE" if top_provenance == PROVENANCE_EXCHANGE_OBSERVED else "BROKER_OPTION_QUOTE"
        )
    elif atm_row and not atm_row["is_theoretical_only"] and atm_provenance == PROVENANCE_SIMULATED:
        top_provenance = PROVENANCE_SIMULATED
        top_chain_status = DataStatus.SIMULATED
        top_price_source = "SIMULATED_OPTION_CHAIN"
    elif has_observed_ltp:
        top_provenance = observed_rows[0]["provenance"]
        if top_provenance == PROVENANCE_HISTORICAL:
            top_chain_status = DataStatus.HISTORICAL
            top_price_source = "HISTORICAL_PROVIDER_DATA"
        elif top_provenance == PROVENANCE_SIMULATED:
            top_chain_status = DataStatus.SIMULATED
            top_price_source = "SIMULATED_OPTION_CHAIN"
        else:
            top_chain_status = "PARTIAL"
            top_price_source = (
                "OFFICIAL_EXCHANGE_QUOTE" if top_provenance == PROVENANCE_EXCHANGE_OBSERVED else "BROKER_OPTION_QUOTE"
            )
    else:
        top_provenance = PROVENANCE_UNAVAILABLE
        top_chain_status = DataStatus.UNAVAILABLE
        top_price_source = "THEORETICAL_BLACK_SCHOLES_MODEL"

    is_simulated_chain = top_provenance == PROVENANCE_SIMULATED
    is_historical_chain = top_provenance == PROVENANCE_HISTORICAL

    return {
        "spot_price": spot_price,
        "atm_strike": atm_strike,
        "recommended_strike": atm_strike if atm_has_verified_executable_ltp else None,
        "theoretical_strike_estimate": atm_strike,
        "strike_step": step,
        "pcr": pcr,
        "pcr_sentiment": pcr_sentiment,
        "oi_provenance": oi_top_provenance,
        "has_observed_ltp": has_observed_ltp,
        "strike_matrix": strike_comparisons,
        "oi_alerts": alerts,
        "option_chain_status": top_chain_status,
        "price_source": top_price_source,
        "provenance": top_provenance,
        "theoretical_provenance": PROVENANCE_CALCULATED,
        "is_simulated": is_simulated_chain,
        "is_theoretical_only": not atm_has_verified_executable_ltp and not is_simulated_chain and not is_historical_chain,
    }

