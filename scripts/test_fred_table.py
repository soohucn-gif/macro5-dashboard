import unittest
from unittest.mock import patch
import fetch_all
from fred_table import parse_table

PAGE = b"""<th>Series ID</th><td>DFII5</td>
<th>Date Range</th><td>2025-01-01 to 2025-01-03</td>
<th>DATE</th><th>VALUE</th><tbody>
<tr><th>2025-01-01</th><td>0</td></tr>
<tr><th>2025-01-02</th><td>.</td></tr></tbody>
<div id="extra-rows">#2025-01-03| -0.25</div>"""
EXPECTED = [('2025-01-01', 0), ('2025-01-03', -0.25)]


class TestTable(unittest.TestCase):
    def setUp(self):
        fetch_all._fred.cache_clear()
        self.addCleanup(fetch_all._fred.cache_clear)

    def test_extra(self):
        self.assertEqual(parse_table(PAGE, 'DFII5'), EXPECTED)

    def test_fail_closed(self):
        for page in (PAGE.split(b'<div')[0], PAGE[:-3], PAGE.replace(b'DFII5', b'DFII10'),
                     PAGE.replace(b'#2025-01-03', b'#2025-01-02'), PAGE.replace(b'-0.25', b'nan'),
                     PAGE.replace(b'#', b''), b'<html>blocked</html>'):
            with self.assertRaises(ValueError):
                parse_table(page, 'DFII5')

    def test_routing(self):
        def get(url, **kw):
            if 'fredgraph.csv' in url:
                raise RuntimeError('unavailable')
            self.assertEqual(url, 'https://fred.stlouisfed.org/data/DFII5')
            return kw['parse'](PAGE)
        with patch.object(fetch_all, 'http_get', side_effect=get) as mock:
            for _ in range(2):
                self.assertEqual(fetch_all._fred('DFII5'), EXPECTED)
            self.assertEqual(mock.call_count, 2)

    def test_prefer_csv(self):
        with patch.object(fetch_all, 'http_get', return_value=EXPECTED) as mock:
            self.assertEqual(fetch_all._fred('DFII5'), EXPECTED)
            self.assertEqual(mock.call_count, 1)
