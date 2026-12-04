"""The charts of «ICAV» (docs/REQUISITOS.md §7.3): the weekly charts of the ICAV report.

A week goes from Wednesday at 00:00 to the end of Tuesday (decided on 2026-12-02; until then, from
Monday to Sunday). Each chart is a list of variables configured in the admin; each series (point +
source) has one value per day, the mean of that day's measurements. As everywhere, a value with a
qualifier counts as its number, suspect values are left out and a day without data leaves a gap.
As in the report, each day is labeled with its full date and every mean is written over its marker,
so there is no table under the chart: the numbers are also in its Excel workbook.
"""

import datetime
from dataclasses import dataclass, field

from django.utils.text import slugify

from apps.catalog.models import Limit

from .charts import Figure, chart_data, epoch
from .models import WeeklyChart
from .stats import LimitBook, Period, load_samples

WEEK = datetime.timedelta(days=7)
FIRST_WEEKDAY = 2  # a week starts on Wednesday (Monday is 0)
MARGIN = 6 * 3600  # seconds of axis before the first day and after the last


def week_start(day):
    """The Wednesday that starts the week of the day."""
    return day - datetime.timedelta(days=(day.weekday() - FIRST_WEEKDAY) % 7)


def last_full_week(today):
    """The first day of the last week that is over: the one that ended last Tuesday."""
    return week_start(today) - WEEK


@dataclass
class Panel:
    item: WeeklyChart
    days: list
    stale: list = field(default_factory=list)  # variables without data in the week
    chart: dict | None = None

    @property
    def figure(self):
        """The chart, titled with the dates as it writes them: 'Fenoles (mg/L) · semana del
        18/11/2026 al 24/11/2026'."""
        if self.chart is None:
            return None
        unit = f" ({self.chart['unit']})" if self.chart["unit"] else ""
        return Figure(
            f"grafica-icav-{self.item.pk}",
            self.chart,
            f"{self.item.title}{unit} · semana del {self.days[0]:%d/%m/%Y} al {self.days[-1]:%d/%m/%Y}",
            f"icav_{self.days[0]:%Y-%m-%d}_{slugify(self.item.title)}",
        )


def unique(items):
    """The items in order, each once."""
    return list(dict.fromkeys(items))


def build_panel(item, first_day):
    last_day = first_day + datetime.timedelta(days=6)
    panel = Panel(item, days=[first_day + datetime.timedelta(days=n) for n in range(7)])
    variables = [entry.variable for entry in item.items.all()]
    if not variables:
        return panel
    points = unique(variable.point for variable in variables)
    parameters = unique(variable.parameter for variable in variables)
    limits = Limit.objects.filter(parameter__in=parameters, point__in=points).select_related("point", "parameter")
    books = {parameter.pk: LimitBook([limit for limit in limits if limit.parameter_id == parameter.pk]) for parameter in parameters}
    samples = load_samples(variables, first_day, last_day)
    panel.stale = [variable for variable in variables if not samples.get(variable.pk)]

    panel.chart = chart_data(parameters, points, variables, samples, books, first_day, last_day, Period.DAY)
    # A day's mean is drawn at its 00:00: the axis goes from the first day's to the last day's, with
    # a quarter of a day on each side so their markers are not cut. As in the report, each day is
    # labeled with its full date ("18/11/2026") and every mean is written over its marker.
    panel.chart["start"] = epoch(first_day) - MARGIN
    panel.chart["end"] = epoch(last_day) + MARGIN
    panel.chart["days"] = True
    panel.chart["fullDates"] = True
    panel.chart["valueLabels"] = True
    return panel


def build_panels(first_day):
    items = WeeklyChart.objects.prefetch_related(
        "items__variable__point", "items__variable__parameter", "items__variable__source"
    )
    return [build_panel(item, first_day) for item in items]
