import json
from decimal import Decimal

from django.core.serializers.json import DjangoJSONEncoder
from django.http import Http404
from django.shortcuts import render

from . import reports
from .exports import EXPORT_LABELS, EXPORTS, stream_csv
from .permissions import dashboard_permission
from .ranges import GROUPS, PRESETS, parse_range


class _Encoder(DjangoJSONEncoder):
    def default(self, o):
        if isinstance(o, Decimal):
            return float(o)
        return super().default(o)


def _script_safe(text):
    """Make JSON safe to embed in a <script> tag (movie names are admin text, but never trust it)."""
    return text.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


@dashboard_permission('dashboard.view_dashboard')
def home(request):
    rng = parse_range(request.GET)
    data = reports.build_dashboard(rng)
    charts = {
        'trend': {'labels': [r['label'] for r in data['trend']], 'revenue': [r['revenue'] for r in data['trend']],
                  'bookings': [r['bookings'] for r in data['trend']], 'tickets': [r['tickets'] for r in data['trend']]},
        'hours': {'labels': [r['label'] for r in data['peak_hours']], 'bookings': [r['bookings'] for r in data['peak_hours']],
                  'shows': [r['tickets_for_shows'] for r in data['peak_hours']]},
        'movies': {'labels': [r['name'] for r in data['movies']], 'tickets': [r['tickets'] for r in data['movies']]},
        'users': {'labels': [r['label'] for r in data['users']], 'new': [r['new'] for r in data['users']],
                  'total': [r['total'] for r in data['users']]},
    }
    can_export = request.user.has_perm('dashboard.export_reports')
    peak = max(data['peak_hours'], key=lambda r: r['bookings'])
    return render(request, 'dashboard/index.html', {
        'rng': rng, 'data': data, 'charts_json': _script_safe(json.dumps(charts, cls=_Encoder)), 'presets': PRESETS, 'groups': GROUPS,
        'can_export': can_export, 'exports': EXPORT_LABELS, 'peak_hour': peak if peak['bookings'] else None,
        'has_sales': data['headline']['bookings'] > 0,
        'max_theater_revenue': max((t['revenue'] for t in data['theaters']['top']), default=0) or 1,
    })


@dashboard_permission('dashboard.export_reports')
def export(request, report):
    builder = EXPORTS.get(report)
    if builder is None:
        raise Http404
    rng = parse_range(request.GET)
    header, rows = builder(rng)
    return stream_csv(f'bookmyseat-{report}-{rng.start.isoformat()}_{rng.end.isoformat()}.csv', header, rows)
