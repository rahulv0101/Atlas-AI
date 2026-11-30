"""Summarise saved Python dumps with matching local symbols; never attach live.

Raw dumps and debugger output stay local. Function names and hashes are enough
for the shareable report. This does not prove the cause of a preceding exception.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


def classify(output):
    matched='(private pdb symbols)' in output and 'mismatched pdb' not in output.lower()
    functions=list(dict.fromkeys(re.findall(r'python312!([A-Za-z_][A-Za-z_0-9]*)',output)))
    state='unresolved'
    if matched and 'faulthandler_thread' in functions and 'dump_frame' in functions:
        state='confirmed_timer_traceback_fault'
    elif matched and 'faulthandler_exc_handler' in functions and 'dump_frame' in functions:
        state='fault_while_reporting_another_exception_original_cause_unresolved'
    return {'state':state,'matching_private_symbols':matched,'python_functions':functions}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--debugger',type=Path,required=True)
    parser.add_argument('--symbols',type=Path,required=True)
    parser.add_argument('--images',type=Path,required=True)
    parser.add_argument('--dump',type=Path,action='append',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();results=[]
    for dump in args.dump:
        run=subprocess.run([str(args.debugger),'-z',str(dump.resolve()),'-y',str(args.symbols.resolve()),
            '-i',str(args.images.resolve()),'-c','.reload /f python312.dll;.ecxr;k;lmvm python312;q'],
            capture_output=True,text=True,timeout=45)
        result=classify(run.stdout+run.stderr) if run.returncode==0 else {'state':'debugger_failed'}
        results.append({'dump_name':dump.name,'dump_sha256':hashlib.sha256(dump.read_bytes()).hexdigest(),**result})
    report={'schema':'atlas_saved_native_dump_review_v1','dumps':results,
        'symbol_sha256':hashlib.sha256((args.symbols/'python312.pdb').read_bytes()).hexdigest(),
        'scope':'Saved dumps only; matching function stacks do not prove the origin of an earlier exception.',
        'broker_eligible':False,'orders_sent':0}
    args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':main()
