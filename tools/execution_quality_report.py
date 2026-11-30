"""Summarize measured dispatch evidence; never infer fills from broker history."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from atlas_ai.atomic_files import atomic_json
from atlas_ai.execution.cost_evidence import finite


def distribution(values):
    values=sorted(values)
    if not values:return {"samples":0,"mean":None,"p50":None,"p95":None}
    def quantile(q):
        at=(len(values)-1)*q;lo=int(at);hi=min(lo+1,len(values)-1)
        return values[lo]+(values[hi]-values[lo])*(at-lo)
    return {"samples":len(values),"mean":sum(values)/len(values),"p50":quantile(.5),"p95":quantile(.95)}


def summarize(rows, *, account_scope=None):
    measured=[];diagnostic_fills=[];diagnostics=0;unknown=0;seen=set()
    for row in rows:
        if row.get("schema")!="atlas_execution_cost_v1":continue
        key=tuple(row.get(k) for k in ("started_at","source","order_id","deal_id"))
        if key in seen:continue
        seen.add(key)
        value=finite(row.get("adverse_fill_difference_bps"))
        if row.get("diagnostic"):
            diagnostics+=1
            if row.get("filled") is True and value is not None:diagnostic_fills.append(row)
            continue
        if row.get("filled") is not True or value is None:
            unknown+=1;continue
        measured.append(row)
    scoped=[r for r in measured if account_scope and r.get('account_scope')==account_scope]
    return {"checked_at":datetime.now(timezone.utc).isoformat(),"state":"collecting" if measured else "diagnostic_only" if diagnostic_fills else "awaiting_measured_fills",
        "measured_fill_observations":len(measured),"diagnostic_dispatches_excluded":diagnostics,
        "diagnostic_measured_fill_observations":len(diagnostic_fills),
        "diagnostic_adverse_request_to_fill_bps":distribution([float(r["adverse_fill_difference_bps"]) for r in diagnostic_fills]),
        "diagnostic_dispatch_ms":distribution([v for r in diagnostic_fills if (v:=finite(r.get("dispatch_ms"))) is not None and v>=0]),
        "unmeasured_or_unfilled_dispatches":unknown,
        "adverse_request_to_fill_bps":distribution([float(r["adverse_fill_difference_bps"]) for r in measured]),
        "dispatch_ms":distribution([v for r in measured if (v:=finite(r.get("dispatch_ms"))) is not None and v>=0]),
        "entry_observations":sum(r.get("source")=="entry" for r in measured),
        "exit_observations":sum(r.get("source") in {"intraday_close","legacy_close"} for r in measured),
        "scoped_measured_fill_observations":len(scoped),
        "unscoped_measured_fill_observations":sum(not r.get('account_scope') for r in measured),
        "other_account_fill_observations":sum(bool(r.get('account_scope')) and r.get('account_scope')!=account_scope for r in measured),
        "scoped_entry_observations":sum(r.get('source')=='entry' for r in scoped),
        "scoped_exit_observations":sum(r.get('source') in {'intraday_close','legacy_close'} for r in scoped),
        "scope_note":"All-fill summaries are descriptive. Legacy unscoped and other-account fills cannot calibrate the current account.",
        "calibration_blockers":["Representative account-scoped entry and exit samples are required.",
            "Broker fees and complete lifecycle attribution require independent reconciliation.",
            "Native stop/target exits may have no dispatch quote; missing exit costs must remain unknown.",
            "A reviewed cost profile is required before any use in a new frozen validation."],
        "strategy_performance_proven":False,"cost_calibration_ready":False,"broker_eligible":False,"orders_sent":0,
        "limitations":["Request-to-fill differences are not a measurement of venue-only slippage.",
            "Exit attribution requires lifecycle evidence; entry and exit counts are not complete trades.",
            "Diagnostic demo fills are measured separately and cannot prove natural execution or generalize to live-account costs.",
            "No measured costs are substituted automatically into frozen experiments or trading policy."]}


def build_report(storage_dir, *, settings=None):
    rows=[];invalid=0
    for path in sorted((Path(storage_dir)/"execution_quality").glob("dispatches_*.jsonl"))[-31:]:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row=json.loads(line)
                if not isinstance(row,dict):raise ValueError("invalid_row")
                rows.append(row)
            except (ValueError,TypeError):invalid+=1
    from atlas_ai.config.settings import load_settings
    from atlas_ai.learning.observation_checkpoint import account_scope
    result=summarize(rows,account_scope=account_scope(settings or load_settings()));result["invalid_journal_rows"]=invalid
    path=Path(storage_dir)/'execution_quality/broker_cost_review.json'
    if path.exists():
        try:
            observed=json.loads(path.read_text())
            from atlas_ai.decision_record import digest
            if (observed.get('schema')!='atlas_broker_cost_review_v1' or observed.get('account_scope')!=account_scope(settings or load_settings())
                    or observed.get('broker_eligible') is not False or observed.get('orders_sent')!=0
                    or digest({k:v for k,v in observed.items() if k!='content_sha256'})!=observed.get('content_sha256')):raise ValueError('invalid_cost_review_boundary')
            result['broker_history_costs']={k:observed.get(k) for k in ('state','checked_at','currency','broker_recorded_fills','broker_recorded_roundtrips','broker_recorded_charges_on_attributed_fills','historical_quote_observations','historical_quote_entry_observations','historical_quote_exit_observations','limitations')}
        except (OSError,ValueError,TypeError):result['broker_history_costs']={'state':'unavailable_or_review_required'}
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--storage-dir",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True);args=p.parse_args()
    result=build_report(args.storage_dir)
    atomic_json(args.output,result)
    print(json.dumps(result))


if __name__=="__main__":main()
