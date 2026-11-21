"""Date-range handling for the dashboard.

A range is always made of whole local days and is half-open in the database
(``start <= value < end``), so the index on the timestamp columns can be used.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.utils import timezone

GROUPS = [('day', 'Daily'), ('week', 'Weekly'), ('month', 'Monthly'), ('year', 'Yearly')]
GROUP_KEYS = [key for key, _ in GROUPS]
PRESETS = [
    ('today', 'Today'), ('7d', 'Last 7 days'), ('30d', 'Last 30 days'), ('90d', 'Last 90 days'),
    ('this_month', 'This month'), ('last_month', 'Last month'), ('this_year', 'This year'), ('365d', 'Last 12 months'),
]
DEFAULT_PRESET = '30d'
MAX_DAYS = 1830            # five years


@dataclass(frozen=True)
class DateRange:
    start: date                     # first day, inclusive
    end: date                       # last day, inclusive
    group: str = 'day'
    preset: str = ''
    errors: tuple = field(default_factory=tuple)

    @property
    def days(self):
        return (self.end - self.start).days + 1

    @property
    def start_dt(self):
        return _local_midnight(self.start)

    @property
    def end_dt(self):
        """Exclusive upper bound: midnight after the last day."""
        return _local_midnight(self.end + timedelta(days=1))

    @property
    def query_string(self):
        return f'start={self.start.isoformat()}&end={self.end.isoformat()}&group={self.group}'


def _local_midnight(day):
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())


def preset_range(preset, today):
    if preset == 'today':
        return today, today
    if preset == '7d':
        return today - timedelta(days=6), today
    if preset == '90d':
        return today - timedelta(days=89), today
    if preset == '365d':
        return today - timedelta(days=364), today
    if preset == 'this_month':
        return today.replace(day=1), today
    if preset == 'last_month':
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if preset == 'this_year':
        return today.replace(month=1, day=1), today
    return today - timedelta(days=29), today          # 30d (default)


def auto_group(days):
    if days <= 45:
        return 'day'
    if days <= 200:
        return 'week'
    if days <= 1100:
        return 'month'
    return 'year'


def _parse_day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def parse_range(params, today=None):
    """Build a DateRange from request.GET, falling back to a sane default (with a message) on bad input."""
    today = today or timezone.localdate()
    errors = []
    start_raw, end_raw = (params.get('start') or '').strip(), (params.get('end') or '').strip()
    preset = params.get('range', '')
    start = end = None

    if start_raw or end_raw:                                              # custom range wins over presets
        start, end = _parse_day(start_raw), _parse_day(end_raw)
        if start is None or end is None:
            errors.append('Please enter both dates as YYYY-MM-DD; showing the default range instead.')
            start = end = None
        elif end < start:
            errors.append('The end date is before the start date; showing the default range instead.')
            start = end = None
        elif (end - start).days + 1 > MAX_DAYS:
            errors.append(f'The range can be at most {MAX_DAYS // 365} years; showing the default range instead.')
            start = end = None
        preset = ''
    if start is None:
        preset = preset if preset in dict(PRESETS) else DEFAULT_PRESET
        start, end = preset_range(preset, today)

    group = params.get('group')
    if group not in GROUP_KEYS:
        group = auto_group((end - start).days + 1)
    return DateRange(start=start, end=end, group=group, preset=preset, errors=tuple(errors))


# --- period helpers (for filling gaps so charts have a continuous axis) -------------------------

def truncate(day, group):
    if group == 'week':
        return day - timedelta(days=day.weekday())                         # Monday, like PostgreSQL date_trunc
    if group == 'month':
        return day.replace(day=1)
    if group == 'year':
        return day.replace(month=1, day=1)
    return day


def next_period(day, group):
    if group == 'week':
        return day + timedelta(days=7)
    if group == 'month':
        return (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    if group == 'year':
        return day.replace(year=day.year + 1)
    return day + timedelta(days=1)


def period_starts(rng):
    current, out = truncate(rng.start, rng.group), []
    while current <= rng.end:
        out.append(current)
        current = next_period(current, rng.group)
    return out


def period_label(day, group):
    if group == 'week':
        return f'Wk {day:%d %b}'
    if group == 'month':
        return f'{day:%b %Y}'
    if group == 'year':
        return f'{day:%Y}'
    return f'{day:%d %b}'
