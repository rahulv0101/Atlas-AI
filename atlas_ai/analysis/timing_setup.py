"""Bounded closed-M5 setup observations. No execution permission or state mutation.

The momentum profile is a research hypothesis, not a replacement live rule.
Reconstruction from the pinned candle prefix keeps restart/poll order irrelevant.
"""
import math
import pandas as pd
from atlas_ai.decision_record import digest
from atlas_ai.strategies.indicators import atr

RULES = {'version': 'm5_timing_setup_v1', 'lookback': 5, 'max_break_age': 3,
         'break_body_fraction': .55, 'break_range_atr': .75,
         'touch_buffer_atr': .10, 'breach_atr': .25,
         'confirmation_body_fraction': .40, 'confirmation_close_outer_fraction': .35,
         'clearance_atr': .05, 'max_entry_distance_atr': 1., 'confirmation_bars_after_touch': 1,
         'supported_candidate': 'momentum_continuation', 'authority': 'research_only'}


def track(frame, side, now):
    result={'schema':'atlas_m5_setup_track_v1','side':side,'state':'unavailable',
            'confirmed':False,'broker_eligible':False,'orders_sent':0,'rules_sha256':digest(RULES)}
    def out(state, message, **extra):
        return {**result,'state':state,'next_condition':message,**extra}
    if side not in {'buy','sell'}:return out('not_applicable','No directional candidate.')
    try:
        clock=pd.Timestamp(now)
        if clock.tzinfo is None:raise ValueError('aware_clock_required')
        f=frame.copy();times=pd.to_datetime(f.time,utc=True)
        if times.isna().any() or not times.is_unique or not times.is_monotonic_increasing:
            raise ValueError('ordered_unique_candles_required')
        f=f.loc[times+pd.Timedelta(minutes=5)<=clock].tail(60).reset_index(drop=True)
        times=pd.to_datetime(f.time,utc=True)
        if len(f)<20:raise ValueError('twenty_closed_candles_required')
        if not 0 <= (clock-times.iloc[-1]-pd.Timedelta(minutes=5)).total_seconds()<300:
            raise ValueError('latest_closed_M5_required')
        if not times.tail(20).diff().dropna().eq(pd.Timedelta(minutes=5)).all():raise ValueError('M5_gap')
        values=f[['open','high','low','close']].astype(float)
        if not all(math.isfinite(x) and x>0 for x in values.to_numpy().flat):raise ValueError('invalid_OHLC')
        if ((values.high<values.max(axis=1)) | (values.low>values.min(axis=1))).any():raise ValueError('inconsistent_OHLC')
        result['bar_utc']=times.iloc[-1].isoformat()
        result['candles_sha256']=digest([{**r,'time':str(r['time'])} for r in f[['time','open','high','low','close']].to_dict('records')])
        sign=1 if side=='buy' else -1;vol=atr(f);last=len(f)-1
        # Search extra old bars solely to report expiration. Never fall back to
        # an older setup after a newer break has failed or been consumed.
        for k in range(last, max(14,last-10), -1):
            prior=f.iloc[k-5:k];bar=f.iloc[k];a=float(vol.iloc[k-1])
            if not math.isfinite(a) or a<=0:continue
            level=float(prior.high.max() if sign==1 else prior.low.min());span=float(bar.high-bar.low)
            if not (span>=RULES['break_range_atr']*a and sign*float(bar.close-bar.open)>=RULES['break_body_fraction']*span
                    and sign*(float(bar.close)-level)>RULES['clearance_atr']*a
                    and sign*(float(f.close.iloc[k-1])-level)<=0):continue
            result.update(level=level,break_at=times.iloc[k].isoformat(),bars_since_break=last-k,
                          setup_id=digest({'rules':result['rules_sha256'],'side':side,'at':times.iloc[k].isoformat(),'level':level}))
            if last-k>RULES['max_break_age']:return out('expired','Setup expired; wait for a new M5 structure break.')
            touch=None;confirmed=None
            for j in range(k+1,last+1):
                row=f.iloc[j];extreme=float(row.low if sign==1 else row.high)
                if sign*(extreme-level)<-RULES['breach_atr']*a:
                    return out('invalidated',f'M5 level {level:.2f} was breached; wait for a new setup.')
                touches=extreme<=level+RULES['touch_buffer_atr']*a if sign==1 else extreme>=level-RULES['touch_buffer_atr']*a
                if touch is None and touches:touch=j;result['retest_at']=times.iloc[j].isoformat()
                if touch is None:continue
                if j-touch>RULES['confirmation_bars_after_touch']:
                    return out('expired','Retest confirmation window expired; wait for a new setup.')
                span=float(row.high-row.low)
                outer=float(row.high-row.close if sign==1 else row.close-row.low)/span if span>0 else 1.
                if (span>0 and sign*float(row.close-row.open)>=RULES['confirmation_body_fraction']*span
                        and outer<=RULES['confirmation_close_outer_fraction']
                        and sign*(float(row.close)-level)>=RULES['clearance_atr']*a
                        and sign*float(row.close-f.close.iloc[j-1])>0):
                    confirmed=j;break
            if confirmed is not None:
                result['confirmation_at']=times.iloc[confirmed].isoformat()
                if confirmed!=last:return out('consumed','Confirmation belongs to an earlier M5 candle; wait for a fresh setup.')
                if sign*(float(f.close.iloc[-1])-level)>RULES['max_entry_distance_atr']*a:
                    return out('overextended','Confirmation closed too far from the retest level.')
                return out('confirmed','Closed-M5 retest and directional momentum confirmed for research review.',confirmed=True)
            direction='above' if sign==1 else 'below'
            if touch is not None:
                return out('waiting_momentum',f'Waiting for a directional M5 close {direction} {level:.2f} with a clear candle body.')
            return out('waiting_retest',f'Waiting for M5 price to retest {level:.2f}, hold the level and close {direction} it.')
        return out('waiting_break','Waiting for a fresh directional M5 structure break.')
    except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
        return out('unavailable','Setup evidence is unavailable: '+str(exc))


def next_live_condition(timing):
    missing=set(timing.get('missing') or [])
    tf=(timing.get('observed') or {}).get('entry_timeframe','M5')
    needs=[]
    if missing & {'tradable_location','fresh_entry_or_retest'}:
        needs.append(f'a closed-{tf} pullback or strategy-verified retest at a valid entry location')
    if 'strong_or_turning_m1_momentum' in missing:needs.append(f'strong or turning {tf} candle momentum')
    if 'structure_hold' in missing:needs.append('the continuation structure to hold')
    if 'sweep_rejection_or_structure_reclaim' in missing:needs.append('a confirmed sweep rejection or structure reclaim')
    if 'new_york_extra_momentum_confirmation' in missing:needs.append('New York session momentum confirmation')
    return 'Waiting for '+', '.join(needs)+'.' if needs else ('Timing checks passed; remaining execution gates still apply.' if timing.get('passed') else 'Waiting for the recorded timing conditions to pass.')
