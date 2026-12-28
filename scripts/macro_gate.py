from datetime import date
from decimal import Decimal
import math
from typing import Any, Dict, List, Mapping, Tuple

PP_THRESHOLDS: Dict[str, Decimal] = {
    "dfii10": Decimal("0.10"),
    "be10y": Decimal("0.10"),
    "erp": Decimal("0.15"),
}

PCT_THRESHOLDS: Dict[str, Decimal] = {
    "sp500": Decimal("2.0"),
    "gold": Decimal("3.0"),
    "btc": Decimal("5.0"),
    "gpu": Decimal("5.0"),
}

THRESHOLDS: Dict[str, Decimal] = {**PP_THRESHOLDS, **PCT_THRESHOLDS}


def _parse_entry(key: str, item: Any) -> Tuple[date, Decimal]:
    if key not in THRESHOLDS:
        raise ValueError(f"Unknown indicator key: {key!r}")
    if not isinstance(item, (list, tuple)) or len(item) != 2:
        raise ValueError(f"Entry for {key!r} must be [YYYY-MM-DD, value]")

    raw_date, raw_value = item
    if (
        not isinstance(raw_date, str)
        or len(raw_date) != 10
        or not raw_date.isascii()
        or raw_date[4] != "-"
        or raw_date[7] != "-"
        or not (
            raw_date[:4].isdigit()
            and raw_date[5:7].isdigit()
            and raw_date[8:10].isdigit()
        )
    ):
        raise ValueError(f"Invalid date format for {key!r}: {raw_date!r}")
    parsed_date = date.fromisoformat(raw_date)

    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float, Decimal)):
        raise ValueError(f"Invalid numeric value for {key!r}: {raw_value!r}")

    if isinstance(raw_value, float):
        if not math.isfinite(raw_value):
            raise ValueError(f"Non-finite value for {key!r}: {raw_value!r}")
        value = Decimal(str(raw_value))
    elif isinstance(raw_value, Decimal):
        if not raw_value.is_finite():
            raise ValueError(f"Non-finite value for {key!r}: {raw_value!r}")
        value = raw_value
    else:
        value = Decimal(raw_value)

    if key in PCT_THRESHOLDS and value <= 0:
        raise ValueError(f"Price indicator {key!r} must be > 0, got {raw_value!r}")

    return parsed_date, value


def _parse_snapshot(snapshot: Any, name: str) -> Dict[str, Tuple[date, Decimal]]:
    if not isinstance(snapshot, Mapping):
        raise ValueError(f"{name} must be a mapping")
    parsed: Dict[str, Tuple[date, Decimal]] = {}
    for key, item in snapshot.items():
        if not isinstance(key, str):
            raise ValueError(f"Unknown indicator key: {key!r}")
        parsed[key] = _parse_entry(key, item)
    return parsed


def choose(current: Mapping[str, Any], previous: Mapping[str, Any], *, month_change=True) -> List[str]:
    """Return sorted indicator keys that trigger a macro dashboard update."""
    cur_map = _parse_snapshot(current, "current")
    prev_map = _parse_snapshot(previous, "previous")

    selected: List[str] = []
    for key, (cur_date, cur_val) in cur_map.items():
        if key not in prev_map:
            selected.append(key)
            continue

        prev_date, prev_val = prev_map[key]
        if cur_date < prev_date:
            raise ValueError(
                f"Date regression for {key!r}: {cur_date.isoformat()} < {prev_date.isoformat()}"
            )

        if month_change and (cur_date.year, cur_date.month) != (prev_date.year, prev_date.month):
            selected.append(key)
            continue

        delta = abs(cur_val - prev_val)
        if key in PP_THRESHOLDS:
            if delta >= PP_THRESHOLDS[key]:
                selected.append(key)
        else:
            if delta * Decimal("100") >= PCT_THRESHOLDS[key] * prev_val:
                selected.append(key)

    selected.sort()
    return selected
