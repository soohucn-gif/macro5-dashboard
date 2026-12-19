import csv
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest

from cloud_signals import run, SPECS


class Signals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name)
        self.day = dt.date(2026,12,3)
        self.state = self.p/'signals/baseline.json'
        self.source()

    def source(self, value=100, age=0):
        fields = {'inflation_expectations': []}
        for file, key, *_ in SPECS.values():
            fields.setdefault(file, []).append(key)
        stamp = self.day - dt.timedelta(days=age)
        for name, keys in fields.items():
            with (self.p/(name+'.csv')).open('w') as f:
                w = csv.writer(f)
                w.writerow(['date','gpu','segment']+keys)
                for date, v in [('2026-11-30',100),(str(stamp),value)]:
                    w.writerow([date,'H100','neo-cloud']+[v]*len(keys))
        self.rep = dict(run_at_utc=str(self.day)+'T04:00:00+00:00',
                        jobs=[dict(job=x,ok=True,rows=2) for x in fields])
        self.report = self.p/'fetch_report.json'
        self.report.write_text(json.dumps(self.rep))

    def test_replay(self):
        self.assertTrue(run(self.p,self.day)['monthly'])
        first=self.state.read_bytes()
        run(self.p,self.day)
        self.assertEqual(first,self.state.read_bytes())
        self.day += dt.timedelta(days=1)
        self.source()
        self.assertFalse(run(self.p,self.day)['monthly'])
        self.assertFalse((self.state.parent/(str(self.day)+'.md')).exists())
        self.source(110)
        self.assertEqual(len(run(self.p,self.day)['changed']),7)
        self.assertEqual(len(list(self.state.parent.glob('*.md'))),2)

    def test_partial_or_stale(self):
        run(self.p,self.day)
        first=self.state.read_bytes()
        self.rep['jobs'][2]['ok']=False
        self.report.write_text(json.dumps(self.rep))
        with self.assertRaises(ValueError): run(self.p,self.day)
        self.day += dt.timedelta(days=20)
        self.source(age=15)
        with self.assertRaises(ValueError): run(self.p,self.day)
        self.assertEqual(first,self.state.read_bytes())
