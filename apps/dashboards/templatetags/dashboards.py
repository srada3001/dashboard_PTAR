from django import template

from apps.measurements.models import format_taken_at
from apps.measurements.values import format_number

from .. import slop

register = template.Library()


@register.filter
def num(value, decimals=None):
    """7.25 → '7,25' with the parameter's decimals; nothing for a missing value."""
    if value is None:
        return ""
    return format_number(value, decimals)


@register.filter
def amount(value, decimals=2):
    """32315.6 → '32.315,60': barrels, with thousands; nothing for a missing value."""
    return slop.amount(value, decimals)


@register.filter
def taken(sample):
    """When a sample was taken: '2026-10-07 16:00', '2026-10-07 a. m.' or '2026-10-07'."""
    return format_taken_at(sample.taken_at, sample.precision)


@register.simple_tag(takes_context=True)
def excel_url(context, figure):
    """The page itself, with what it shows, asked for the Excel workbook of one of its charts
    (views.chart_excel)."""
    query = context["request"].GET.copy()
    query["excel"] = figure.id
    return f"?{query.urlencode()}"
