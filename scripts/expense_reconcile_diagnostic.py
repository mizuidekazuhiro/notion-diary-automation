"""Fixed metadata only. Diagnostic evidence is never a retry or execution grant."""
import json,os,re,sys
from pathlib import Path
PHASES={'START','GATE_START','READ_SCHEMAS','READ_EXPENSES','READ_DAILY_LOG','COMPARE','PLAN','INPUT_HOLD','WRITE_INTENT','ACK_VALIDATED','REPLY_RECEIVED','WRITE_UNKNOWN','COMPLETE','GATE_CLOSE','GATE_CLOSE_RETURNED'}
REASONS={'NONE','GATE_HOLD','SCHEMA_MISMATCH','AMOUNT_UNKNOWN','NOTION_READ_HTTP','WORKER_HTTP','WORKER_INVALID_RESULT','TRANSPORT','FORMAT','UNEXPECTED'}
def reason(error):
    value=str(error) if isinstance(error,(RuntimeError,SystemExit)) else ''
    if value=='reconciliation_hold':return 'GATE_HOLD'
    if value=='expense_reconcile_schema_mismatch':return 'SCHEMA_MISMATCH'
    if value=='expense_amount_unknown':return 'AMOUNT_UNKNOWN'
    if re.fullmatch(r'notion_read_http_[1-5][0-9]{2}',value):return 'NOTION_READ_HTTP'
    if re.fullmatch(r'expense_worker_http_[1-5][0-9]{2}',value):return 'WORKER_HTTP'
    if value=='expense_worker_invalid_result':return 'WORKER_INVALID_RESULT'
    if type(error).__name__ in {'Timeout','ConnectionError','RequestException'}:return 'TRANSPORT'
    if isinstance(error,(ValueError,TypeError,KeyError)):return 'FORMAT'
    return 'UNEXPECTED'
def valid(row):
    if not isinstance(row,dict) or set(row)!={'schema','seq','phase','day','reason','effect'}:return False
    if row['schema']!='EXPENSE_DIAGNOSTIC_1' or type(row['seq']) is not int or row['seq']<1:return False
    if row['phase'] not in PHASES or row['reason'] not in REASONS:return False
    if row['effect'] not in {'NO_WRITE_INTENT','POSSIBLE_UNKNOWN','ACK_VALIDATED','REPLY_RECEIVED'}:return False
    if row['day'] is not None:
        from datetime import date
        try:
            if not isinstance(row['day'],str) or str(date.fromisoformat(row['day']))!=row['day']:return False
        except ValueError:return False
    return True
class Diagnostic:
    def __init__(self,path=None):
        self.path=Path(path) if path else None;self.seq=0;self.day=None
        self.effect='NO_WRITE_INTENT';self.phase='START';self.enabled=self.path is not None
        if self.enabled:
            try:
                with self.path.open('x',encoding='utf8'):pass
            except OSError:self.enabled=False
    def step(self,phase,day=None,error=None):
        if phase not in PHASES:raise ValueError('DIAGNOSTIC_PHASE')
        if phase=='WRITE_INTENT':self.effect='POSSIBLE_UNKNOWN'
        elif phase=='ACK_VALIDATED':self.effect='ACK_VALIDATED'
        elif phase=='REPLY_RECEIVED':self.effect='REPLY_RECEIVED'
        elif phase=='INPUT_HOLD':self.effect='NO_WRITE_INTENT'
        self.phase=phase;self.day=day;self.seq+=1
        row={'schema':'EXPENSE_DIAGNOSTIC_1','seq':self.seq,'phase':phase,'day':day,'reason':reason(error) if error else 'NONE','effect':self.effect}
        if not valid(row):
            # Diagnostic rejection must never become a new business failure.
            self.enabled=False
            return
        if self.enabled:
            try:
                with self.path.open('a',encoding='utf8',newline='\n') as f:
                    f.write(json.dumps(row,separators=(',',':'))+'\n');f.flush();os.fsync(f.fileno())
            except OSError:self.enabled=False
    def failure(self,error):self.step(self.phase,self.day,error)
def replay(path):
    # No raw file output, even if a different file is supplied accidentally.
    try:
        raw=Path(path).read_bytes()
        if len(raw)>1048576 or (raw and not raw.endswith(b'\n')):raise ValueError()
        rows=[json.loads(x) for x in raw.decode('utf8',errors='strict').splitlines()]
        if not rows or not all(valid(x) and x['seq']==i for i,x in enumerate(rows,1)):raise ValueError()
    except (OSError,ValueError,UnicodeError):
        print('EXPENSE_DIAGNOSTIC_UNAVAILABLE');return 1
    for row in rows:print(json.dumps(row,separators=(',',':')),flush=True)
    return 0
if __name__=='__main__':raise SystemExit(replay(sys.argv[1]) if len(sys.argv)==2 else 1)
