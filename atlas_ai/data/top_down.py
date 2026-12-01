"""Closed-candle H1 direction for M5 entries, with D1/H4/M15 context."""
import math
import pandas as pd
from atlas_ai.data.timeframe_bias import bias_from_closes

TIMEFRAMES = ("D1", "H4", "H1", "M15")
MINUTES = {"D1":1440, "H4":240, "H1":60, "M15":15, "M5":5}
POLICY = "top_down_h1_direction_m5_entry_v3"


def closed_bars(frame, timeframe, now, *, broker_timezone="UTC"):
    now=pd.Timestamp(now)
    if now.tzinfo is None:raise ValueError("aware_evaluation_time_required")
    if frame.empty or "time" not in frame:raise ValueError("missing_candles")
    times=pd.to_datetime(frame.time,utc=True)
    if times.duplicated().any() or not times.is_monotonic_increasing:
        raise ValueError("unordered_or_duplicate_candles")
    if timeframe=="D1":
        # Broker daily boundaries follow local calendar days across DST.
        ends=times.map(lambda at: (at.tz_convert(broker_timezone)+pd.DateOffset(days=1)).tz_convert("UTC"))
    else:ends=times+pd.Timedelta(minutes=MINUTES[timeframe])
    mask=ends<=now
    result=frame.loc[mask].copy()
    if len(result)<30:raise ValueError("insufficient_closed_candles")
    age=(now-ends.loc[mask].iloc[-1]).total_seconds()
    freshness_basis="elapsed_time"
    if timeframe=="D1" and age>MINUTES[timeframe]*120:
        local_now=now.tz_convert(broker_timezone)
        monday=local_now.normalize()
        last_end=ends.loc[mask].iloc[-1].tz_convert(broker_timezone)
        forming=times[(times<=now)&(ends>now)]
        current_monday=any(at.tz_convert(broker_timezone).normalize()==monday for at in forming)
        # A Friday D1 bar closes at Saturday's broker midnight. On Monday,
        # require today's forming D1 bar as independent proof the feed resumed.
        # Its price is never included in the directional calculation.
        if (local_now.weekday()==0 and last_end==monday-pd.DateOffset(days=2)
                and current_monday):
            age=(now-monday.tz_convert("UTC")).total_seconds()
            freshness_basis="weekend_confirmed_by_current_daily_bar"
    if age>MINUTES[timeframe]*120:raise ValueError("stale_closed_candles")
    closes=[float(v) for v in result.close.tail(30)]
    if any(not math.isfinite(v) or v<=0 for v in closes):raise ValueError("invalid_closed_prices")
    result.attrs.update(freshness_basis=freshness_basis,freshness_age_seconds=age)
    return result


def collect(feed, now, *, broker_timezone="UTC"):
    details={};evidence={}
    for tf in TIMEFRAMES:
        try:
            frame=closed_bars(feed.get_rates_for_timeframe(tf,bars=90),tf,now,broker_timezone=broker_timezone)
            bias=bias_from_closes(frame.close)
            recent=frame.tail(20)
            high=float(recent.high.max());low=float(recent.low.min())
            if not all(math.isfinite(v) and v>0 for v in [high,low]) or low>high:
                raise ValueError("invalid_liquidity_reference")
            details[tf]=bias
            from atlas_ai.decision_record import candle_manifest
            evidence[tf]={"candle_manifest": candle_manifest(frame, tf, broker_timezone=broker_timezone), "bias":bias,"last_closed_bar_utc":pd.to_datetime(frame.time.iloc[-1],utc=True).isoformat(),
                "closed_bars":len(frame),"recent_high":high,"recent_low":low,
                "freshness_basis":frame.attrs["freshness_basis"],"freshness_age_seconds":frame.attrs["freshness_age_seconds"],
                "recent_closes":[float(v) for v in frame.close.tail(6)],
                "basis":"10_vs_30_closed_close_average","status":"available"}
        except Exception as exc:
            details[tf]="unknown"
            evidence[tf]={"bias":"unknown","status":"unavailable","reason":str(exc) if isinstance(exc,ValueError) else type(exc).__name__}
    sides=set(details.values())
    aggregate=next(iter(sides)) if len(sides)==1 and sides <= {"buy","sell"} else "mixed"
    bias=details['H1']
    return {"policy":POLICY,"enabled":True,"entry_timeframe":"M5","confirm_tf":"H1",
        "context_tfs":list(TIMEFRAMES),"details":details,"evidence":evidence,"bias":bias,
        "direction_timeframe":"H1","all_timeframes_bias":aggregate,
        "aligned":aggregate in {"buy","sell"},"closed_candles_only":True,"evaluated_at":pd.Timestamp(now).isoformat()}


def entry_gate(context, side):
    if side not in {"buy", "sell"}:
        return {"passed": False, "reason": "no_directional_entry"}
    details = context.get("details", {})
    evidence = context.get("evidence", {})
    def confirms(tf):
        return details.get(tf) == side and evidence.get(tf, {}).get("status") == "available"
    supporters = ['H1'] if confirms('H1') else []
    missing = [] if supporters else ['H1']
    valid = (context.get("policy") == POLICY and context.get("entry_timeframe") == "M5"
             and context.get("closed_candles_only") is True)
    passed = valid and not missing
    h1_bias=details.get('H1','unknown')
    h1_status=evidence.get('H1',{}).get('status','unavailable')
    confirmation_state=('confirmed' if passed else 'invalid_context' if not valid else
        'unavailable' if h1_status!='available' else 'neutral' if h1_bias=='flat' else
        'opposed' if h1_bias in {'buy','sell'} else 'unknown_direction')
    return {"passed": passed, "policy": POLICY, "side": side,
            "confirmation_state":confirmation_state,"H1_direction":h1_bias,"H1_evidence_status":h1_status,
            "nonconfirming_timeframes": missing, "supporting_timeframes": supporters,
            "context_only_timeframes": ["D1", "H4", "M15"], "requirement": "H1 direction matches M5 entry",
            "reason": ("h1_direction_confirms_m5" if passed else
                       "higher_timeframe_confluence_required" if valid else "invalid_confluence_context")}


def entry_gate_message(result):
    """Explain the unchanged gate without conflating opposition with missing data."""
    side=str(result.get('side','unknown')).upper();state=result.get('confirmation_state')
    prefix=f'H1 direction required for M5 {side}: '
    if state=='confirmed':return f'H1 direction confirms M5 {side}; remaining entry checks still apply.'
    if state=='opposed':
        direction=str(result['H1_direction']).upper()
        return prefix+f'H1 is {direction}, opposing this {side} candidate. Waiting for an M5 {direction} setup aligned with H1 or a change in H1 direction. Remaining entry checks still apply.'
    if state=='neutral':return prefix+'H1 is neutral. Waiting for a directional H1 bias that matches the M5 entry.'
    if state=='unavailable':return prefix+'H1 candle evidence is unavailable. Waiting for fresh, verified closed-H1 data.'
    if state=='unknown_direction':return prefix+'H1 data is available but its direction is undetermined. Waiting for a valid directional H1 bias.'
    return prefix+'the H1/M5 evidence contract is invalid; waiting for valid closed-candle evidence.'
