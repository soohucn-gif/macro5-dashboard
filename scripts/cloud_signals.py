"""Compare public market series without local services or API keys."""
import csv
import datetime as dt
import json
import os
from pathlib import Path
from macro_gate import choose
from common import DATA

SPECS={
 'dfii10':('real_rates','dfii10','10 年实际利率 %',8),
 'be10y':('real_rates','t10yie','10 年盈亏平衡通胀率 %',8),
 'erp':('erp_monthly','erp_t12m','隐含 ERP（过去 12 月口径）%',65),
 'sp500':('equity_indices','sp500','标普 500 点',8),
 'gold':('gold','usd_per_oz','黄金 美元/盎司',6),
 'btc':('bitcoin','close','BTC 美元',4),
 'gpu':('gpu_rental','usd_per_hr','H100 neo-cloud 美元/小时',10)}


def save(path, text):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(text,encoding='utf-8')
    os.replace(tmp,path)


def run(data,day):
    report=json.loads((data/'fetch_report.json').read_text())
    stamp=dt.datetime.fromisoformat(report['run_at_utc'])
    if stamp.tzinfo is None or (day-stamp.date()).days not in (0,1):
        raise ValueError("stale report")
    required={'real_rates','inflation_expectations','equity_indices','gold','bitcoin','gpu_rental','erp_monthly'}
    good={j['job'] for j in report['jobs'] if j['ok'] is True and j.get('rows',0)>0}
    if not required.issubset(good):
        raise ValueError("missing sources "+str(sorted(required-good)))
    out=data/'signals'
    state=out/'baseline.json'
    old=json.loads(state.read_text()) if state.exists() else {}
    if old.get('asof','')>day.isoformat():
        raise ValueError('time regression')
    # A second daily refresh keeps the same comparison date.
    if old.get('asof')==day.isoformat():
        old=old['before']
    now={}; prev={}; prior={}
    for key,(file,field,label,age) in SPECS.items():
        with (data/(file+'.csv')).open() as f:
            pairs=[(r['date'],float(r[field])) for r in csv.DictReader(f) if r[field]
                and (key!='gpu' or (r['gpu'],r['segment'])==('H100','neo-cloud'))]
        if any(b[0]<=a[0] for a,b in zip(pairs,pairs[1:])):raise ValueError('dates')
        if not 0 <= (day-dt.date.fromisoformat(pairs[-1][0])).days <= age:raise ValueError('stale '+key)
        now[key]=pairs[-1]
        prev[key]=old.get('values',{}).get(key,pairs[-2])
        prior[key]=next(x for x in reversed(pairs) if x[0][:7]<day.isoformat()[:7])
    selected=choose(now,prev,month_change=False)
    month=day.isoformat()[:7]
    monthly=old.get('month')!=month and day.day>=3
    if monthly or selected:
        ref=prior if monthly else prev
        lines=['# 宏观看板 · '+day.isoformat()+' UTC','',
            ('月度核对，上月末可用值与当前值对照' if monthly else '相对上次检查达到门槛')+'。变动按百分点或相对百分比计算。','',
            '| 项目 | 对照日 | 对照值 | 观测日 | 当前值 | 变化 |','|---|---|---:|---|---:|---:|']
        for k,(_,_,label,_) in SPECS.items():
            d,v=now[k]; t,b=ref[k]
            diff=f'{v-b:+.2f} 个百分点' if k in ('dfii10','be10y','erp') else f'{100*(v/b-1):+.2f}%'
            lines.append(f'| {label} | {t} | {b:.10g} | {d} | {v:.10g} | {diff} |')
        lines+=['','取数时点按来源列示。黄金与 BTC 以看板抓取值为准，当日数据可能修订。黄金来源为 '+next(j.get('source','看板') for j in report['jobs'] if j['job']=='gold')+'。',
                '','采集时点 '+report['run_at_utc']+'。变化按原始数值计算。']
    out.mkdir(exist_ok=True)
    candidate=out/(day.isoformat()+'.md')
    before={k:v for k,v in old.items() if k!='before'}
    if monthly or selected:
        save(candidate,'\n'.join(lines)+'\n')
    elif candidate.exists():
        candidate.unlink()
    payload=dict(asof=day.isoformat(),values=now,month=month if monthly else old.get('month'),
                 before=before,changed=selected,monthly=monthly)
    save(state,json.dumps(payload,sort_keys=True,indent=2)+'\n')
    print('Validated',len(now),'series. Monthly:',monthly,'Changed:',selected)
    return payload

if __name__=='__main__':
    run(Path(DATA),dt.datetime.now(dt.timezone.utc).date())
