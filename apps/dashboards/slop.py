"""The daily SLOP report (docs/REQUISITOS.md §7.4): the «Jefatura Turno» sheet of the SLOP workbook.

The 24 variables are ROMSS's daily movements, in barrels, captured in the «SLOP» form (the catalog
is data: catalog/0015). The rows of the report and their formulas are the sheet's, so they are
here, by point and parameter code:
- production (net) = inventory of the day − inventory of the day before + everything delivered;
- balance = change of inventory − (received from plants + recovered in the collectors − drains and
  sludge − everything delivered). It must be 0; when it is not, a ROMSS movement is wrong.
In the SLOP, 0 is a value: no movement that day. An empty cell is a value that does not exist, so a
total that needs it is "incomplete" that day, never computed as 0. Month and year means and totals
only use the days that have the value, and say how many are missing. Movements may be negative:
that is how ROMSS records its corrections (decided on 2026-11-18). Suspect values are left out,
as everywhere.
"""

import datetime
import io
from collections import defaultdict
from dataclasses import dataclass, field

from django.utils import timezone
from openpyxl import Workbook

from apps.catalog.models import Limit, Variable
from apps.measurements.models import Measurement

from .charts import Figure, epoch, point_color
from .export import bold, date_cell, header
from .stats import LimitBook, Period, day_span

SOURCE = "ROMSS"
DAY = datetime.timedelta(days=1)
MARGIN = 6 * 3600  # seconds of axis before the first day and after the last one
MONTH_MARGIN = 15 * 86400


@dataclass(frozen=True)
class Item:
    """One of the 24 variables, by its point and parameter codes (the source is ROMSS)."""

    label: str
    point: str
    parameter: str
    short: str = ""  # the column of the month's detail, as in the sheet

    @property
    def key(self):
        return (self.point.lower(), self.parameter.lower())


INVENTORY = Item("Inventario", "Tanques de SLOP", "Inventario SLOP")
GASOIL = Item("Gasóleo", "Gasóleo", "SLOP entregado")
FUEL_OIL = Item("Combustóleo", "Combustóleo", "SLOP entregado")
TO_PLANTS = [
    Item("U-2700 · UOP I", "U-2700", "SLOP entregado"),
    Item("U-4200 · UOP II", "U-4200", "SLOP entregado"),
    Item("U-550 · Orthoflow", "U-550", "SLOP entregado"),
]
FROM_PLANTS = [
    Item("U-4700 · HDT", "U-4700", "SLOP recibido", "HDT"),
    Item("U-2700 · UOP I", "U-2700", "SLOP recibido", "UOP I"),
    Item("U-4200 · UOP II", "U-4200", "SLOP recibido", "UOP II"),
    Item("Topping (U-150/200/250/2000/2100)", "Topping", "SLOP recibido", "Topping"),
    Item("U-550 · Orthoflow", "U-550", "SLOP recibido", "Orthoflow"),
    Item("D-3381 · Parafinas/Aromáticos", "D-3381", "SLOP recibido", "Parafinas/Aromáticos"),
    Item("U-2800 · Viscorreductora", "U-2800", "SLOP recibido", "Viscorreductora"),
]
COLLECTORS = [
    Item("Sep Sur (SE-3010/20/30)", "Sep Sur", "SLOP recuperado", "Sep Sur"),
    Item("Sep Norte (SE-3050)", "SE-3050", "SLOP recuperado", "Sep Norte"),
    Item("Sep Balance (SE-3060)", "SE-3060", "SLOP recuperado", "Sep Balance"),
    Item("U-4000 · PTAR (tratamiento de lodos)", "U-4000", "SLOP recuperado", "Tricanter"),
]
DRAINS = [
    Item("Sep Sur · drenado", "Sep Sur", "SLOP drenado"),
    Item("Sep Sur · lodos entregados", "Sep Sur", "Lodos entregados"),
    Item("Sep Norte · drenado", "SE-3050", "SLOP drenado"),
    Item("Sep Norte · lodos entregados", "SE-3050", "Lodos entregados"),
    Item("Sep Balance · drenado", "SE-3060", "SLOP drenado"),
    Item("Sep Balance · lodos entregados", "SE-3060", "Lodos entregados"),
    Item("U-4000 · drenado", "U-4000", "SLOP drenado"),
]
DELIVERIES = [GASOIL, FUEL_OIL, *TO_PLANTS]
ITEMS = [INVENTORY, *DELIVERIES, *FROM_PLANTS, *COLLECTORS, *DRAINS]


def is_zero(difference):
    """A balance that closes, with the two decimals of ROMSS."""
    return abs(difference) < 0.005


class Ledger:
    """The values of the SLOP variables, day by day, and what the sheet computes from them."""

    def __init__(self, values):
        self.values = values  # {item key: {day: value}}

    def value(self, item, day):
        return self.values.get(item.key, {}).get(day)

    def total(self, items, day):
        values = [self.value(item, day) for item in items]
        return None if any(value is None for value in values) else sum(values)

    def missing(self, items, day):
        return [item for item in items if self.value(item, day) is None]

    def inventory(self, day):
        return self.value(INVENTORY, day)

    def change(self, day):
        today, before = self.inventory(day), self.inventory(day - DAY)
        return None if today is None or before is None else today - before

    def delivered(self, day):
        return self.total(DELIVERIES, day)

    def received(self, day):
        return self.total(FROM_PLANTS, day)

    def recovered(self, day):
        return self.total(COLLECTORS, day)

    def drained(self, day):
        return self.total(DRAINS, day)

    def production(self, day):
        change, delivered = self.change(day), self.delivered(day)
        return None if change is None or delivered is None else change + delivered

    def balance(self, day):
        parts = (self.change(day), self.received(day), self.recovered(day), self.drained(day), self.delivered(day))
        if any(part is None for part in parts):
            return None
        change, received, recovered, drained, delivered = parts
        return change - (received + recovered - drained - delivered)


# ---------------------------------------------------------------- rows of the report


@dataclass(frozen=True)
class Line:
    label: str
    compute: object  # (ledger, day) → value or None
    level: int = 0  # 0: a main row; 1: a detail under it
    summed: bool = True  # the inventory has no month or year total, only means


def item_line(item, level=1, label=None):
    return Line(label or item.label, lambda ledger, day: ledger.value(item, day), level)


def total_line(label, items):
    return Line(label, lambda ledger, day: ledger.total(items, day))


LINES = [
    Line("Inventario", Ledger.inventory, summed=False),
    Line("Producción de SLOP (neta)", Ledger.production),
    item_line(GASOIL, 0, "Total entregado a gasóleo"),
    item_line(FUEL_OIL, 0, "Total entregado a combustóleo"),
    total_line("Total entregado a plantas", TO_PLANTS),
    *(item_line(item) for item in TO_PLANTS),
    total_line("Total recuperado de plantas (bruto)", FROM_PLANTS),
    *(item_line(item) for item in FROM_PLANTS),
    total_line("Total recuperado en colectores (bruto)", COLLECTORS),
    *(item_line(item) for item in COLLECTORS),
    total_line("Total drenajes y retiro de lodos", DRAINS),
    *(item_line(item) for item in DRAINS),
]


@dataclass(frozen=True)
class Summary:
    """The days of a period: the daily mean and the total of those with a value, and how many have none."""

    mean: float | None
    total: float | None
    days: int
    missing: int


def summarize(values, summed=True):
    present = [value for value in values if value is not None]
    return Summary(
        mean=sum(present) / len(present) if present else None,
        total=sum(present) if summed and present else None,
        days=len(present),
        missing=len(values) - len(present),
    )


@dataclass
class ReportLine:
    line: Line
    day: float | None
    previous: float | None
    month: Summary
    year: Summary

    @property
    def periods(self):
        return (self.month, self.year)


@dataclass(frozen=True)
class Balance:
    change: float | None
    received: float | None
    recovered: float | None
    drained: float | None
    delivered: float | None
    difference: float | None

    @property
    def closes(self):
        """True or False, or None when the day is incomplete."""
        return None if self.difference is None else is_zero(self.difference)


@dataclass(frozen=True)
class Column:
    """A column of the month's detail."""

    label: str
    group: str
    compute: object
    summed: bool = True


DETAIL = [
    Column("Inventario", "", Ledger.inventory, summed=False),
    Column("Producción neta", "", Ledger.production),
    Column("Total entregado", "", Ledger.delivered),
    *(Column(item.short, "Recibido de plantas", lambda ledger, day, item=item: ledger.value(item, day)) for item in FROM_PLANTS),
    *(Column(item.short, "Recuperado en colectores", lambda ledger, day, item=item: ledger.value(item, day)) for item in COLLECTORS),
    Column("Drenajes y lodos", "", Ledger.drained),
    Column("Cuadre", "", Ledger.balance, summed=False),
]


@dataclass
class Report:
    day: datetime.date
    lines: list
    balance: Balance
    missing_today: list  # items without a value on the day
    suspect_today: list  # of those, the ones with a suspect value (left out until someone reviews it)
    missing_variables: list  # items that are not in the catalog
    window: object  # the inventory's operating limit in force on the day, or None
    detail_days: list  # [(day, [value per DETAIL column])]
    detail_summary: list  # [Summary per DETAIL column]
    unbalanced_days: int  # days of the month whose balance does not close
    figures: dict = field(default_factory=dict)  # {name: charts.Figure}

    @property
    def inventory_out_of_window(self):
        inventory = self.lines[0].day
        if inventory is None or self.window is None:
            return False
        low, high = self.window.min_value, self.window.max_value
        return (low is not None and inventory < low) or (high is not None and inventory > high)

    def detail_groups(self):
        """[(group, [columns])] for the two header rows of the detail table; a column without a
        group is a group of its own, with an empty name."""
        groups = []
        for column in DETAIL:
            if groups and column.group and groups[-1][0] == column.group:
                groups[-1][1].append(column)
            else:
                groups.append((column.group, [column]))
        return groups

    def detail_rows(self):
        """(day, values, whether its balance fails to close) for each day of the month."""
        return [(day, values, values[-1] is not None and not is_zero(values[-1])) for day, values in self.detail_days]

    def detail_totals(self):
        """(column, Summary) for the total rows of the detail table."""
        return list(zip(DETAIL, self.detail_summary))


def find_variables():
    """{item key: Variable} of the ROMSS variables of the report that exist."""
    found = {}
    rows = Variable.objects.filter(source__code__iexact=SOURCE).select_related("point", "parameter")
    for variable in rows:
        found[(variable.point.code.lower(), variable.parameter.code.lower())] = variable
    return {item.key: found[item.key] for item in ITEMS if item.key in found}


def load_values(variables, first_day, last_day):
    """{item key: {day: value}} without suspect values."""
    by_id = {variable.pk: key for key, variable in variables.items()}
    start, end = day_span(first_day, last_day)
    rows = (
        Measurement.objects.filter(variable__in=by_id, suspect=False, taken_at__gte=start, taken_at__lt=end)
        .order_by("taken_at")
        .values_list("variable_id", "taken_at", "value")
    )
    values = defaultdict(dict)
    for variable_id, taken_at, value in rows.iterator(chunk_size=5000):
        values[by_id[variable_id]][timezone.localtime(taken_at).date()] = value
    return values


def suspect_items(variables, day):
    """The items whose value of the day is suspect: it exists, but is left out until someone reviews it."""
    start, end = day_span(day, day)
    ids = set(
        Measurement.objects.filter(variable__in=variables.values(), suspect=True, taken_at__gte=start, taken_at__lt=end)
        .values_list("variable_id", flat=True)
    )
    return [item for item in ITEMS if item.key in variables and variables[item.key].pk in ids]


def days_between(first_day, last_day):
    return [first_day + datetime.timedelta(days=n) for n in range((last_day - first_day).days + 1)]


def build_report(day):
    year_start = day.replace(month=1, day=1)
    month_start = day.replace(day=1)
    variables = find_variables()
    # The production of the first day of the year needs the inventory of the day before it.
    ledger = Ledger(load_values(variables, min(year_start, day - DAY) - DAY, day))
    month_days = days_between(month_start, day)
    year_days = days_between(year_start, day)

    lines = []
    for line in LINES:
        lines.append(ReportLine(
            line=line,
            day=line.compute(ledger, day),
            previous=line.compute(ledger, day - DAY),
            month=summarize([line.compute(ledger, d) for d in month_days], line.summed),
            year=summarize([line.compute(ledger, d) for d in year_days], line.summed),
        ))

    detail_days = [(d, [column.compute(ledger, d) for column in DETAIL]) for d in month_days]
    detail_summary = [
        summarize([values[index] for _, values in detail_days], column.summed) for index, column in enumerate(DETAIL)
    ]
    balances = [ledger.balance(d) for d in month_days]

    limits = list(Limit.objects.filter(
        point__code__iexact=INVENTORY.point, parameter__code__iexact=INVENTORY.parameter, kind=Limit.Kind.OPERATING,
    ).select_related("point", "parameter"))
    window = LimitBook(limits)
    in_force = window.in_force(limits[0].point_id, day) if limits else []

    report = Report(
        day=day,
        lines=lines,
        balance=Balance(
            change=ledger.change(day), received=ledger.received(day), recovered=ledger.recovered(day),
            drained=ledger.drained(day), delivered=ledger.delivered(day), difference=ledger.balance(day),
        ),
        missing_today=ledger.missing(ITEMS, day),
        suspect_today=suspect_items(variables, day),
        missing_variables=[item for item in ITEMS if item.key not in variables],
        window=in_force[0] if in_force else None,
        detail_days=detail_days,
        detail_summary=detail_summary,
        unbalanced_days=sum(1 for value in balances if value is not None and not is_zero(value)),
    )
    report.figures = build_figures(ledger, day, month_days, limits)
    return report


# ---------------------------------------------------------------- charts


# The colors of the report's series, the same on every chart.
COLORS = {"inventory": point_color(0), "production": point_color(1), "delivered": point_color(2), "recovered": point_color(3)}


def window_limits(limits, first_day, last_day):
    """The inventory window, while it is in force, as charts.js draws limits."""
    drawn = []
    for limit in LimitBook(limits).overlapping(limits[0].point_id, first_day, last_day) if limits else []:
        start = max(limit.valid_from or first_day, first_day)
        end = min(limit.valid_to or last_day, last_day) + DAY
        bounds = [value for value in (limit.min_value, limit.max_value) if value is not None]
        drawn.append({
            "parameter": 0, "point": 0, "color": COLORS["inventory"],
            "text": "Ventana del inventario: " + " – ".join(f"{amount(value, 0)} bbl" for value in bounds),
            "values": bounds, "from": epoch(start), "to": epoch(end),
        })
    return drawn


def line_chart(series, start, end, *, period=None, limits=(), days=False):
    """A chart for static/js/charts.js: each series is one "point" of its legend, all of ROMSS.
    `series`: [(name, color, [(day, value or mean, days with a value)])]."""
    return {
        "unit": "bbl",
        "start": start,
        "end": end,
        "period": period,
        # Daily values: a missing day breaks the line; monthly means: a missing month.
        "gap": (Period.LENGTH[period] if period else DAY).total_seconds() * 1.5,
        "qualified": False,
        "days": days,
        "countLabel": ["día", "días"],
        "parameters": [{"code": "SLOP", "name": "SLOP", "dash": []}],
        "points": [{"code": name, "color": color, "hasData": any(v is not None for _, v, _ in rows)} for name, color, rows in series],
        "sources": [{"code": SOURCE, "shape": "circle", "symbol": "circle"}],
        "series": [
            {
                "name": name, "parameter": 0, "point": index, "source": 0, "decimals": 2,
                "data": [
                    [epoch(d), value, n, 0] if period else [epoch(d), value, "", "d"]
                    for d, value, n in rows if value is not None
                ],
            }
            for index, (name, color, rows) in enumerate(series)
        ],
        "limits": list(limits),
    }


def month_means(ledger, compute, year_days):
    """[(first day of the month, mean of the days with a value, how many)] of the year up to the day."""
    groups = defaultdict(list)
    for d in year_days:
        value = compute(ledger, d)
        if value is not None:
            groups[d.replace(day=1)].append(value)
    starts = sorted({d.replace(day=1) for d in year_days})
    return [(start, sum(groups[start]) / len(groups[start]) if groups[start] else None, len(groups[start])) for start in starts]


def build_figures(ledger, day, month_days, limits):
    """The charts of the page, by name, with the titles and file names of what their buttons download."""
    first, last = month_days[0], month_days[-1]
    year_days = days_between(day.replace(month=1, day=1), day)
    daily = lambda compute: [(d, compute(ledger, d), 1) for d in month_days]  # noqa: E731
    month_start = epoch(first) - MARGIN
    month_end = epoch(last) + MARGIN
    year_start = epoch(year_days[0]) - MONTH_MARGIN
    year_end = epoch(day.replace(day=1)) + MONTH_MARGIN
    on = f"{day:%Y-%m-%d}"

    origins = [
        ("Sep Sur", ledger.value(COLLECTORS[0], day)),
        ("Sep Norte", ledger.value(COLLECTORS[1], day)),
        ("Sep Balance", ledger.value(COLLECTORS[2], day)),
        ("PTAR", ledger.value(COLLECTORS[3], day)),
        ("Plantas", ledger.received(day)),
    ]
    known = [value for _, value in origins if value is not None]
    total = sum(known) if len(known) == len(origins) else None
    return {
        "month_inventory": Figure(
            "grafica-slop-mes-inventario",
            line_chart(
                [("Inventario", COLORS["inventory"], daily(Ledger.inventory))],
                month_start, month_end, limits=window_limits(limits, first, last), days=True,
            ),
            f"Inventario de SLOP (bbl) · días hasta el {on}", f"slop_inventario_dias_{on}",
        ),
        "month_flows": Figure(
            "grafica-slop-mes-flujos",
            line_chart(
                [
                    ("Producción neta", COLORS["production"], daily(Ledger.production)),
                    ("Total entregado", COLORS["delivered"], daily(Ledger.delivered)),
                ],
                month_start, month_end, days=True,
            ),
            f"Producción neta y total entregado de SLOP (bbl) · días hasta el {on}", f"slop_produccion_dias_{on}",
        ),
        "year_inventory": Figure(
            "grafica-slop-ano-inventario",
            line_chart(
                [("Inventario", COLORS["inventory"], month_means(ledger, Ledger.inventory, year_days))],
                year_start, year_end, period=Period.MONTH,
                limits=window_limits(limits, year_days[0], day),
            ),
            f"Inventario de SLOP (bbl), promedio de cada mes · hasta el {on}", f"slop_inventario_meses_{on}",
        ),
        "year_flows": Figure(
            "grafica-slop-ano-flujos",
            line_chart(
                [
                    ("Producción neta", COLORS["production"], month_means(ledger, Ledger.production, year_days)),
                    ("Total entregado", COLORS["delivered"], month_means(ledger, Ledger.delivered, year_days)),
                ],
                year_start, year_end, period=Period.MONTH,
            ),
            f"Producción neta y total entregado de SLOP (bbl), promedio de cada mes · hasta el {on}",
            f"slop_produccion_meses_{on}",
        ),
        "origins": Figure(
            "grafica-slop-origen",
            {
                "bars": True,
                "unit": "bbl",
                "decimals": 2,
                "color": COLORS["recovered"],
                "categories": [name for name, _ in origins],
                "values": [value for _, value in origins],
                # A share of the day's total only when every origin has its value (and the total is not 0).
                "shares": [100 * value / total if total and value is not None else None for _, value in origins],
            },
            f"Recuperado de SLOP por origen (bbl) · {on}", f"slop_origen_{on}",
        ),
    }


# ---------------------------------------------------------------- numbers and Excel


def amount(value, decimals=2):
    """32315.6 → '32.315,60', as numbers are read here."""
    if value is None:
        return ""
    if round(value, decimals) == 0:
        value = 0.0  # -2.5e-12 is "0,00", not "-0,00"
    text = f"{value:,.{decimals}f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".")


def workbook(report):
    """The day's report and the month's detail, as an Excel workbook."""
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Informe del día")
    sheet.column_dimensions["A"].width = 40
    for letter in "BCDEFGHI":
        sheet.column_dimensions[letter].width = 16
    sheet.append([bold(sheet, "Informe diario de generación de SLOP (bbl), fuente ROMSS")])
    sheet.append(["Día", date_cell(sheet, report.day)])
    sheet.append([])
    header(sheet, "Concepto", "Día", "Día anterior", "Mes: promedio diario", "Mes: total",
           "Año: promedio diario", "Año: total", "Días sin datos en el mes", "Días sin datos en el año")
    for row in report.lines:
        label = ("    " if row.line.level else "") + row.line.label
        sheet.append([
            label if row.line.level else bold(sheet, label), row.day, row.previous,
            row.month.mean, row.month.total, row.year.mean, row.year.total,
            row.month.missing or None, row.year.missing or None,
        ])
    sheet.append([])
    sheet.append([bold(sheet, "Cuadre del día")])
    balance = report.balance
    for label, value in (
        ("Variación del inventario", balance.change),
        ("Recuperado de plantas", balance.received),
        ("Recuperado en colectores", balance.recovered),
        ("Drenajes y retiro de lodos", balance.drained),
        ("Total entregado", balance.delivered),
        ("Diferencia (debe ser 0)", balance.difference),
    ):
        sheet.append([label, value])
    sheet.append([])
    sheet.append([
        "Producción neta = inventario del día − inventario del día anterior + total entregado. "
        "Cuadre = variación del inventario − (recuperado de plantas + recuperado en colectores − drenajes y lodos − total entregado)."
    ])
    sheet.append(["Una celda vacía es un dato que no hay: los totales que lo necesitan quedan vacíos ese día. 0 quiere decir que no hubo movimiento."])

    detail = book.create_sheet("Detalle del mes")
    detail.column_dimensions["A"].width = 12
    header(detail, "Día", *(f"{column.group}: {column.label}" if column.group else column.label for column in DETAIL))
    for d, values in report.detail_days:
        detail.append([date_cell(detail, d), *values])
    detail.append([
        bold(detail, "Total del mes"),
        *(summary.total if column.summed else None for column, summary in zip(DETAIL, report.detail_summary)),
    ])
    detail.append([
        bold(detail, "Promedio diario"),
        *(summary.mean if column.compute is not Ledger.balance else None for column, summary in zip(DETAIL, report.detail_summary)),
    ])
    content = io.BytesIO()
    book.save(content)
    content.seek(0)
    return content


def filename(day):
    return f"slop_{day:%Y-%m-%d}.xlsx"
