"""Read observations from FRED's public table for the exact same series."""
import datetime
import math
import re


def parse_table(raw, sid):
    page = raw.decode("utf-8")
    meta = dict(re.findall(r"<th\b[^>]*>(Series ID|Date Range)</th>\s*<td[^>]*>([^<]+)</td>", page))
    if meta.get("Series ID", "").strip() != sid:
        raise ValueError("FRED series mismatch")
    first, last = meta.get("Date Range", "").strip().split(" to ")
    sections = re.findall(r"<th[^>]*>DATE</th>\s*<th[^>]*>VALUE</th>.*?<tbody>(.*?)</tbody>", page, re.S)
    if len(sections) != 1:
        raise ValueError("FRED data table not found")
    rows = re.findall(r"<th\b[^>]*>([^<]+)</th>\s*<td\b[^>]*>([^<]*)</td>", sections[0])
    if not rows or len(rows) != sections[0].count("<tr"):
        raise ValueError("Incomplete HTML rows")
    extra = re.findall(r'<div id="extra-rows">(.*?)</div>', page, re.S)
    if len(extra) > 1 or len(extra) != page.count('<div id="extra-rows">'):
        raise ValueError("Invalid continuation")
    if extra:
        for line in extra[0].strip().splitlines():
            if not line.strip().startswith("#"):
                raise ValueError("Invalid continuation row")
            rows.append(line.strip()[1:].split("|"))
    result, previous = [], ""
    for date, value in rows:
        date, value = date.strip(), value.strip()
        if datetime.date.fromisoformat(date).isoformat() != date or date <= previous:
            raise ValueError("FRED date order")
        previous = date
        if value in ("", "."):
            continue
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Non-finite value")
        result.append((date, number))
    if not result or (rows[0][0].strip(), previous) != (first, last):
        raise ValueError("FRED table date range mismatch")
    return result
