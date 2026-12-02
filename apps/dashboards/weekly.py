"""The charts of «ICAV» (docs/REQUISITOS.md §7.3): the weekly charts of the ICAV report.

A week goes from Wednesday at 00:00 to the end of Tuesday (decided on 2026-12-02; until then, from
Monday to Sunday). Each chart is a list of variables configured in the admin; each series (point +
source) has one value per day, the mean of that day's measurements. As everywhere, a value with a
qualifier counts as its number, suspect values are left out and a day without data leaves a gap.
As in the report, each day is labeled with its full date and every mean is written over its marker,
so there is no table under the chart: the numbers are also in the Excel workbook.
"""

import datetime
import io
from dataclasses import dataclass, field

from django.utils.text import slugify
from openpyxl import Workbook

from apps.catalog.models import Limit

from .charts import chart_data, epoch
from .export import date_cell, header
from .models import WeeklyChart
from .stats import LimitBook, Period, aggregate, load_samples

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
class Column:
    """A series with data in the week, as in the Excel sheet of its chart."""

    variable: object
    name: str
    means: dict  # {day: Bucket}


@dataclass
class Panel:
    item: WeeklyChart
    days: list
    columns: list = field(default_factory=list)
    stale: list = field(default_factory=list)  # variables without data in the week
    chart: dict | None = None

    @property
    def chart_id(self):
        return f"grafica-icav-{self.item.pk}"

    @property
    def image_name(self):
        return f"icav_{self.days[0]:%Y-%m-%d}_{slugify(self.item.title)}.png"

    @property
    def image_title(self):
        """The title drawn on the image, with the dates as the chart writes them:
        'Fenoles (mg/L) · semana del 18/11/2026 al 24/11/2026'."""
        unit = f" ({self.chart['unit']})" if self.chart and self.chart["unit"] else ""
        return f"{self.item.title}{unit} · semana del {self.days[0]:%d/%m/%Y} al {self.days[-1]:%d/%m/%Y}"

    def rows(self):
        """(day, [Bucket or None per column]) for each day of the week."""
        return [(day, [column.means.get(day) for column in self.columns]) for day in self.days]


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

    several = len(parameters) > 1
    for variable in variables:
        rows = samples.get(variable.pk)
        if not rows:
            panel.stale.append(variable)
            continue
        name = f"{variable.point} · {variable.source}"
        panel.columns.append(Column(
            variable=variable,
            name=f"{variable.parameter.code} · {name}" if several else name,
            means={bucket.start: bucket for bucket in aggregate(rows, Period.DAY)},
        ))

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


# ---------------------------------------------------------------- Excel


def sheet_title(title, taken):
    """An Excel sheet name: at most 31 characters, none of []:*?/\\, and not repeated."""
    clean = " ".join("".join(" " if char in "[]:*?/\\" else char for char in title).split())[:31].strip() or "Gráfica"
    name, n = clean, 2
    while name.lower() in taken:
        suffix = f" ({n})"
        name, n = clean[: 31 - len(suffix)] + suffix, n + 1
    taken.add(name.lower())
    return name


def workbook(panels, first_day):
    """One sheet per chart: the days in rows, the series in columns, the daily means."""
    book = Workbook(write_only=True)
    last_day = first_day + datetime.timedelta(days=6)
    taken = set()
    for panel in panels:
        sheet = book.create_sheet(sheet_title(panel.item.title, taken))
        sheet.column_dimensions["A"].width = 12
        units = unique(column.variable.parameter.unit for column in panel.columns)
        sheet.append([panel.item.title + (f" ({units[0]})" if len(units) == 1 and units[0] else "")])
        sheet.append(["Semana", date_cell(sheet, first_day), "a", date_cell(sheet, last_day)])
        sheet.append([])
        if not panel.columns:
            sheet.append(["Sin datos en la semana."])
            continue
        header(sheet, "Día", *(column.name for column in panel.columns))
        for day, buckets in panel.rows():
            sheet.append([date_cell(sheet, day), *(bucket.mean if bucket else None for bucket in buckets)])
        sheet.append([])
        sheet.append(["Promedio de las mediciones de cada día. Los valores con «<» o «>» cuentan como su número (el peor caso)."])
        qualified = [
            f"{column.name}, {day:%Y-%m-%d}"
            for column in panel.columns
            for day, bucket in sorted(column.means.items())
            if bucket.qualified
        ]
        if qualified:
            sheet.append(["Promedios con valores «<» o «>»: " + "; ".join(qualified) + "."])
        if panel.stale:
            sheet.append(["Sin datos en la semana: " + "; ".join(f"{v.point} · {v.parameter.code} · {v.source}" for v in panel.stale) + "."])
    if not panels:
        book.create_sheet("ICAV").append(["No hay gráficas del ICAV configuradas."])
    content = io.BytesIO()
    book.save(content)
    content.seek(0)
    return content


def filename(first_day):
    return f"icav_semana_{first_day:%Y-%m-%d}.xlsx"
