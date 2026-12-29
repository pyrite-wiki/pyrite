"""Pure parsers from a frontmatter value to what a protocol table stores (ADR-0056).

Nothing here reads a clock, the index or another entry.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, date, datetime, time, timedelta
from decimal import Context, Decimal, InvalidOperation
from typing import Any, NamedTuple

INT64_MAX = 2**63 - 1


class Interval(NamedTuple):
    """Half-open ``[start, end_excl)`` as ISO text that sorts in time order.

    ``None`` is unbounded on that side. Text and not epoch seconds: a day has no
    time zone, both databases compare it bytewise, and a person can read it.
    """

    start: str | None
    end_excl: str | None
    precision: str


_YEAR = re.compile(r"\d{4}")
_MONTH = re.compile(r"(\d{4})-(\d{2})")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_OFFSET = re.compile(r"(Z|[+-]\d{2}(:?\d{2}){0,2})$", re.I)


def _stamp(moment: datetime) -> str:
    """One text for one instant: midnight is the day's own, as `_day_after` writes it."""
    if moment.time() == time.min:
        return moment.date().isoformat()
    text = moment.isoformat(timespec="microseconds" if moment.microsecond else "seconds")
    return text.removesuffix("+00:00")


def _day_after(day: date) -> str | None:
    return None if day == date.max else (day + timedelta(days=1)).isoformat()


def _moment(moment: datetime, step: timedelta) -> Interval:
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return Interval(_stamp(moment), _stamp(moment + step), "timestamp")


def parse_time(value: Any) -> Interval | None:
    """The interval a value names, or ``None`` when it names none.

    ``2024`` is a year, ``2024-03`` a month, ``2024-03-05`` a day; a timestamp
    is the second (or microsecond) it writes, in UTC when it has an offset.
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, datetime):
            return _moment(
                value,
                timedelta(
                    seconds=0 if value.microsecond else 1,
                    microseconds=1 if value.microsecond else 0,
                ),
            )
        if isinstance(value, date):
            return Interval(value.isoformat(), _day_after(value), "day")
        text = str(value).strip()
        if _YEAR.fullmatch(text):
            year = int(text)
            date(year, 1, 1)
            return Interval(
                f"{year:04d}-01-01", None if year == 9999 else f"{year + 1:04d}-01-01", "year"
            )
        if month := _MONTH.fullmatch(text):
            y, m = int(month[1]), int(month[2])
            first = date(y, m, 1)
            if (y, m) == (9999, 12):
                return Interval(first.isoformat(), None, "month")
            following = date(y + (m == 12), m % 12 + 1, 1)
            return Interval(first.isoformat(), following.isoformat(), "month")
        if _DAY.fullmatch(text):
            day = date.fromisoformat(text)
            return Interval(day.isoformat(), _day_after(day), "day")
        if len(text) > 10 and text[10] in "T " and _DAY.fullmatch(text[:10]):
            moment = datetime.fromisoformat(text)
            if moment.microsecond:
                step = timedelta(microseconds=1)
            else:
                clock = _OFFSET.sub("", text[11:])
                step = timedelta(seconds=1) if clock.count(":") >= 2 else timedelta(minutes=1)
            return _moment(moment, step)
    except (ValueError, OverflowError):
        return None
    return None


#: ISO 4217 minor-unit exponents. A currency not named here has 2.
_EXPONENTS = {
    0: "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF",
    3: "BHD IQD JOD KWD LYD OMR TND",
    2: (
        "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BMD BND BOB BRL BSD BTN BWP BYN "
        "BZD CAD CDF CHF CNY COP CRC CUP CVE CZK DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS "
        "GIP GMD GTQ GYD HKD HNL HTG HUF IDR ILS INR IRR JMD KES KGS KHR KPW KYD KZT LAK LBP LKR "
        "LRD LSL MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD "
        "PAB PEN PGK PHP PKR PLN QAR RON RSD RUB SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN "
        "SVC SYP SZL THB TJS TMT TOP TRY TTD TWD TZS UAH USD UYU UZS VES WST YER ZAR ZMW ZWL"
    ),
}
CURRENCY_SCALES: dict[str, int] = {
    code: exp for exp, codes in _EXPONENTS.items() for code in codes.split()
}
#: The scale of a unit that is no known currency and declares none.
DEFAULT_SCALE = 6
MAX_SCALE = 9

#: Kinds that do not add up. A binding overrides this with ``summable``.
NOT_SUMMABLE = frozenset(
    {"balance", "percent", "percentage", "pct", "rate", "ratio", "per_diem", "price", "index"}
)


def unit_name(value: Any) -> str | None:
    """A unit's one spelling: an ISO currency in capitals, anything else as written."""
    if value is None or isinstance(value, (bool, list, dict)):
        return None
    text = str(value).strip()
    return (text.upper() if text.upper() in CURRENCY_SCALES else text) or None


def unit_scale(unit: str) -> int:
    return CURRENCY_SCALES.get(unit, DEFAULT_SCALE)


#: A number's size and length: what a double can hold, and more digits than
#: any amount has. `1e999999` is nine characters and a million digits.
_MAX_EXPONENT, _MAX_DIGITS = 300, 100
#: Arithmetic that rounds none of them. The default context keeps 28 digits.
EXACT = Context(prec=2 * _MAX_EXPONENT + _MAX_DIGITS)


def parse_number(value: Any) -> Decimal | None:
    """The exact decimal a value writes. A float is the shortest decimal that
    reads back as it, which is the text YAML parsed it from."""
    if isinstance(value, bool) or value is None or isinstance(value, (list, dict)):
        return None
    try:
        number = Decimal(repr(value) if isinstance(value, float) else str(value).strip())
    except (InvalidOperation, ValueError):  # ValueError: an int past what Python spells
        return None
    if not number.is_finite() or len(number.as_tuple().digits) > _MAX_DIGITS:
        return None
    return number if not number or abs(number.adjusted()) <= _MAX_EXPONENT else None


#: What reads as a number, whatever its size.
_NUMERAL = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", re.ASCII)


def is_numeral(text: str) -> bool:
    return bool(_NUMERAL.fullmatch(text.strip()))


def to_minor(number: Decimal, scale: int) -> int | None:
    """``number`` in units of ``10**-scale``; ``None`` when it is not whole there."""
    scaled = number.scaleb(scale, EXACT)
    whole = scaled.to_integral_value(context=EXACT)
    return int(whole) if whole == scaled else None


def from_minor(minor: int, scale: int) -> str:
    """The decimal text of a stored value, with exactly ``scale`` places."""
    sign, digits = ("-" if minor < 0 else ""), str(abs(minor)).rjust(scale + 1, "0")
    return sign + (f"{digits[:-scale]}.{digits[-scale:]}" if scale else digits)


def parse_point(value: Any) -> tuple[float, float] | None:
    """``(lat, lon)`` from ``"lat,lon"``, ``[lat, lon]`` or ``{lat, lon}``."""
    if isinstance(value, dict):
        parts = [value.get("lat", value.get("latitude")), value.get("lon", value.get("longitude"))]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    elif isinstance(value, str):
        parts = [p.strip() for p in value.split(",")]
    else:
        return None
    if len(parts) != 2:
        return None
    numbers = [parse_number(p) for p in parts]
    if numbers[0] is None or numbers[1] is None:
        return None
    lat, lon = float(numbers[0]), float(numbers[1])
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def parse_box(value: Any) -> tuple[float, float, float, float] | None:
    """``(south, west, north, east)``. ``west > east`` crosses the 180th meridian."""
    parts = value.split(",") if isinstance(value, str) else value
    if not isinstance(parts, (list, tuple)) or len(parts) != 4:
        return None
    low, high = parse_point(list(parts[:2])), parse_point(list(parts[2:]))
    if low is None or high is None or low[0] > high[0]:
        return None
    return (*low, *high)


def normal_name(text: str) -> str:
    """The form two spellings of a name share: NFKC, case-folded, single spaces."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())
