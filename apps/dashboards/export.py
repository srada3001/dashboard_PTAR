"""The Excel workbook of one chart (docs/REQUISITOS.md §7.1): «Exportar a Excel», beside the image
buttons of every chart of the dashboard, downloads the data of that chart alone, as charts.js draws
them (charts.Figure), under the title of its image.

- Lines: one row per date (and hour, when the values have one), one column per series, each shown
  with its parameter's decimals; a chart with a label per day lists every day, also those without
  data. A value with «<» or «>» is its number, as it is drawn.
- Bars: one row per bar, with its value and its share of the total.
Under the table, what the chart says beside it: whether they are means, the values or means with
«<» or «>», and the limits.
"""

import datetime
import io

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from apps.measurements.values import format_number

DAY = 86400  # seconds
DATE = "yyyy-mm-dd"
# A chart of means: the title of its first column, the format of its dates and the note under it.
PERIODS = {
    "day": ("Día", DATE, "Promedios diarios."),
    "week": ("Semana del", DATE, "Promedios semanales."),
    "month": ("Mes", "yyyy-mm", "Promedios mensuales."),
}
HOURS = {"a": "a. m.", "p": "p. m.", "d": ""}  # values known by their half of the day, or only by their day


def bold(sheet, value):
    cell = WriteOnlyCell(sheet, value=value)
    cell.font = Font(bold=True)
    return cell


def header(sheet, *titles):
    sheet.append([bold(sheet, title) for title in titles])


def formatted(sheet, value, number_format):
    """A cell shown with a number format; a missing value stays an empty cell."""
    if value is None or number_format is None:
        return value
    cell = WriteOnlyCell(sheet, value=value)
    cell.number_format = number_format
    return cell


def date_cell(sheet, day):
    return formatted(sheet, day, DATE)


def decimals(n):
    """'0.00': a number with n decimals, as the chart writes it."""
    return f"0.{'0' * n}" if n else "0"


def moment(t):
    """Bogotá's wall clock at a time of a chart (charts.epoch reads it as UTC)."""
    return datetime.datetime.fromtimestamp(t, datetime.UTC)


def lines(chart):
    """A chart of lines (charts.chart_data, slop.line_chart): (column titles, their formats, rows, notes)."""
    period, series = chart["period"], chart["series"]
    first, date_format, note = PERIODS.get(period, ("Fecha", DATE, None))
    # An hour column when some value has one: not for means, nor for values known only by their day.
    hours = not period and any(row[3] != "d" for s in series for row in s["data"])
    values, marked = {}, []  # {(time, hour): [the value of each series]}; what has «<» or «>»
    if chart.get("days"):  # a label per day (the ICAV, the SLOP's month): every day, also without data
        for t in range(-(-chart["start"] // DAY) * DAY, chart["end"] + 1, DAY):
            values[(t, "")] = [None] * len(series)
    for column, s in enumerate(series):
        # Means: [time, mean, count, how many with «<» or «>»]; values: [time, value, qualifier, precision].
        for t, value, third, fourth in s["data"]:
            local = moment(t)
            hour = (f"{local:%H:%M}" if fourth == "h" else HOURS[fourth]) if hours else ""
            values.setdefault((t, hour), [None] * len(series))[column] = value
            when = f"{local:%Y-%m}" if period == "month" else f"{local:%Y-%m-%d} {hour}".rstrip()
            if period and fourth:
                marked.append(f"{s['name']}, {when}")
            elif not period and third:
                marked.append(f"{s['name']}, {when} ({third}{format_number(value)})")
    titles = [first, *(["Hora"] if hours else []), *(s["name"] for s in series)]
    formats = [date_format, *([None] if hours else []), *(decimals(s["decimals"]) for s in series)]
    rows = [[moment(t).date(), *([hour] if hours else []), *row] for (t, hour), row in sorted(values.items())]
    notes = [note] if note else []
    if marked:
        what = "Promedios que incluyen valores" if period else "Valores"
        notes.append(f"{what} con «<» o «>», que cuentan como su número (el peor caso): {'; '.join(marked)}.")
    notes.extend(dict.fromkeys(limit["text"] for limit in chart["limits"]))  # each one once
    return titles, formats, rows, notes


def bars(chart):
    """Bars (slop.build_figures): one row per bar, with its value and its share of the total."""
    rows = [list(row) for row in zip(chart["categories"], chart["values"], chart["shares"])]
    return [None, chart["unit"], "% del total"], [None, decimals(chart["decimals"]), "0"], rows, []


def workbook(figure):
    """The data of a chart (a charts.Figure), as an Excel workbook of one sheet."""
    titles, formats, rows, notes = (bars if figure.chart.get("bars") else lines)(figure.chart)
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Datos")
    # Before the first row: a write-only sheet writes the widths of its columns there.
    for column, title in enumerate(titles, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = min(max(len(title or ""), 10) + 2, 40)
    header(sheet, figure.title)
    sheet.append([])
    header(sheet, *titles)
    for row in rows:
        sheet.append([formatted(sheet, value, number_format) for value, number_format in zip(row, formats)])
    if notes:
        sheet.append([])
    for note in notes:
        sheet.append([note])
    content = io.BytesIO()
    book.save(content)
    content.seek(0)
    return content
