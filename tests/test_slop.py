"""The daily SLOP report (docs/REQUISITOS.md §7.4): production, balance, 0 as a value, empty cells
as missing data, month and year, the catalog of ROMSS, the import of «Entrada Datos» and the page."""

import datetime
import importlib
import io

import pytest
from django.apps import apps as django_apps
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.catalog.models import CaptureForm, Limit, SamplingPoint, Source, Variable
from apps.dashboards import slop
from apps.imports.importer import import_workbook
from apps.measurements.models import Measurement, Origin, TimePrecision, period_start

from .test_dashboards import workbook_rows
from .test_imports import NOW, write_map, write_workbook

pytestmark = pytest.mark.django_db

DAY = datetime.date(2026, 11, 16)
BEFORE = DAY - datetime.timedelta(days=1)
MIGRATION = importlib.import_module("apps.catalog.migrations.0015_slop")
NEGATIVE = importlib.import_module("apps.catalog.migrations.0016_slop_negative_movements")


@pytest.fixture
def catalog(biota):
    """The SLOP catalog, as the migration creates it on a database that already has a catalog."""
    SamplingPoint.objects.create(code="SE-3050", name="Separador SE-3050")
    MIGRATION.create_slop(django_apps, None)
    NEGATIVE.allow_negative_movements(django_apps, None)
    return slop.find_variables()  # {item key: Variable}


def put(variables, item, day, value, suspect=False, user=None):
    from apps.accounts.models import User

    user = user or User.objects.get_or_create(username="romss", defaults={"full_name": "ROMSS"})[0]
    return Measurement.objects.create(
        variable=variables[item.key], taken_at=period_start(day, TimePrecision.DAY), time_precision=TimePrecision.DAY,
        value=value, suspect=suspect, origin=Origin.HISTORY, created_by=user,
    )


def fill(variables, day, values=None, inventory=None):
    """Every variable of a day: 0 unless given (0 is a value: no movement)."""
    values = values or {}
    for item in slop.ITEMS:
        if item is slop.INVENTORY:
            value = inventory
        else:
            value = values.get(item, 0.0)
        if value is not None:
            put(variables, item, day, value)


def item(point, parameter):
    return next(i for i in slop.ITEMS if (i.point, i.parameter) == (point, parameter))


SEP_SUR = item("Sep Sur", "SLOP recuperado")
SEP_SUR_DRAINED = item("Sep Sur", "SLOP drenado")
SEP_SUR_SLUDGE = item("Sep Sur", "Lodos entregados")
UOP_I_RECEIVED = item("U-2700", "SLOP recibido")


@pytest.fixture
def november_16(catalog):
    """The 15th and 16th of November 2026 as in the SLOP workbook: on the 16th it closes, on the 15th it does not."""
    fill(catalog, BEFORE - datetime.timedelta(days=1), inventory=32567.54)
    fill(catalog, BEFORE, {SEP_SUR: 54.07, SEP_SUR_DRAINED: 145.18}, inventory=32474.63)
    fill(catalog, DAY, {SEP_SUR: 185.15, UOP_I_RECEIVED: 93.57, SEP_SUR_DRAINED: 400.0, SEP_SUR_SLUDGE: 37.75}, inventory=32315.6)
    return catalog


class TestCatalog:
    def test_the_migration_creates_the_catalog_the_form_and_the_window(self, catalog):
        romss = Source.objects.get(code="ROMSS")
        assert Variable.objects.filter(source=romss).count() == 24
        form = CaptureForm.objects.get(name="SLOP")
        assert form.source == romss and form.schedule == "daily"
        assert form.sections() == ["Inventario", "Entregas", "Recibo de plantas", "Colectores"]
        assert form.items.count() == 24
        assert all(variable.time_resolution == "daily" for variable in form.variables.all())
        window = Limit.objects.get(point__code="Tanques de SLOP", parameter__code="Inventario SLOP")
        assert (window.kind, window.min_value, window.max_value) == (Limit.Kind.OPERATING, None, 25000)
        assert {v.parameter.unit for v in form.variables.all()} == {"bbl"}
        # Movements may be negative (ROMSS's corrections); the inventory never is.
        minimums = {v.parameter.code: v.parameter.physical_min for v in form.variables.all()}
        assert minimums.pop("Inventario SLOP") == 0
        assert set(minimums.values()) == {None}

    def test_a_minimum_set_in_the_admin_is_kept(self, catalog):
        from apps.catalog.models import Parameter

        Parameter.objects.filter(code="SLOP drenado").update(physical_min=-500)
        NEGATIVE.allow_negative_movements(django_apps, None)
        assert Parameter.objects.get(code="SLOP drenado").physical_min == -500

    def test_groups_are_one_point_and_existing_separators_are_reused(self, catalog):
        assert SamplingPoint.objects.filter(code="Sep Sur").exists() and SamplingPoint.objects.filter(code="Topping").exists()
        # Sep Norte is the SE-3050 that already existed (BIOTA analyses its water): not a new point.
        assert SamplingPoint.objects.filter(code="SE-3050").count() == 1
        assert SamplingPoint.objects.get(code="SE-3050").name == "Separador SE-3050"
        assert not SamplingPoint.objects.filter(code__in=["SE-3010", "Sep Norte"]).exists()

    def test_running_it_again_changes_nothing(self, catalog):
        counts = (Variable.objects.count(), CaptureForm.objects.count(), Limit.objects.count(), SamplingPoint.objects.count())
        MIGRATION.create_slop(django_apps, None)
        assert counts == (Variable.objects.count(), CaptureForm.objects.count(), Limit.objects.count(), SamplingPoint.objects.count())

    def test_nothing_happens_without_a_catalog(self, db):
        MIGRATION.create_slop(django_apps, None)
        assert not Source.objects.exists() and not CaptureForm.objects.exists()


class TestDay:
    def test_production_and_balance_as_in_the_sheet(self, november_16):
        report = slop.build_report(DAY)
        lines = {row.line.label: row for row in report.lines}
        assert lines["Inventario"].day == 32315.6 and lines["Inventario"].previous == 32474.63
        assert lines["Producción de SLOP (neta)"].day == pytest.approx(-159.03)
        assert lines["Producción de SLOP (neta)"].previous == pytest.approx(-92.91)
        assert lines["Total recuperado de plantas (bruto)"].day == pytest.approx(93.57)
        assert lines["Total recuperado en colectores (bruto)"].day == pytest.approx(185.15)
        assert lines["Total drenajes y retiro de lodos"].day == pytest.approx(437.75)
        assert report.balance.difference == pytest.approx(0, abs=1e-9)
        assert report.balance.closes is True

    def test_a_balance_that_does_not_close(self, november_16):
        report = slop.build_report(BEFORE)
        assert report.balance.difference == pytest.approx(-1.8)
        assert report.balance.closes is False
        assert slop.build_report(DAY).unbalanced_days == 1  # the 15th; the 14th has no inventory before it

    def test_zero_is_a_value(self, november_16):
        lines = {row.line.label: row for row in slop.build_report(DAY).lines}
        assert lines["Total entregado a plantas"].day == 0
        assert lines["Total entregado a gasóleo"].day == 0
        assert slop.build_report(DAY).missing_today == []

    def test_an_empty_cell_is_not_zero(self, november_16):
        Measurement.objects.filter(variable=november_16[slop.GASOIL.key], taken_at=period_start(DAY, TimePrecision.DAY)).delete()
        report = slop.build_report(DAY)
        lines = {row.line.label: row for row in report.lines}
        assert lines["Total entregado a gasóleo"].day is None
        assert lines["Producción de SLOP (neta)"].day is None  # it needs everything delivered
        assert lines["Total recuperado de plantas (bruto)"].day == pytest.approx(93.57)  # it does not need the gas oil
        assert report.balance.closes is None
        assert report.missing_today == [slop.GASOIL]
        # The 1st to the 14th had no production already; the 16th is missing now, and is not counted as 0.
        assert lines["Producción de SLOP (neta)"].month.missing == 15
        assert lines["Producción de SLOP (neta)"].month.total == pytest.approx(-92.91)

    def test_without_the_inventory_of_the_day_before_there_is_no_production(self, november_16):
        two_days_before = BEFORE - datetime.timedelta(days=1)
        report = slop.build_report(two_days_before)
        assert report.lines[0].day == 32567.54
        assert report.lines[1].day is None  # the 13th has no inventory

    def test_suspect_values_are_left_out_and_named(self, november_16):
        Measurement.objects.filter(variable=november_16[UOP_I_RECEIVED.key], taken_at=period_start(DAY, TimePrecision.DAY)).update(suspect=True)
        report = slop.build_report(DAY)
        assert report.missing_today == [UOP_I_RECEIVED]
        assert report.suspect_today == [UOP_I_RECEIVED]
        assert report.balance.closes is None

    def test_the_inventory_window(self, november_16):
        report = slop.build_report(DAY)
        assert report.window.max_value == 25000
        assert report.inventory_out_of_window


class TestMonthAndYear:
    def test_means_and_totals_use_the_days_with_data(self, november_16):
        report = slop.build_report(DAY)
        production = report.lines[1]
        # The 15th and the 16th have a production; the 1st to the 14th have no data, and the 14th has no day before.
        assert production.month.days == 2 and production.month.missing == 14
        assert production.month.total == pytest.approx(-159.03 - 92.91)
        assert production.month.mean == pytest.approx((-159.03 - 92.91) / 2)
        assert production.year.days == 2

    def test_the_inventory_has_means_but_no_total(self, november_16):
        inventory = slop.build_report(DAY).lines[0]
        assert inventory.month.total is None and inventory.year.total is None
        assert inventory.month.mean == pytest.approx((32567.54 + 32474.63 + 32315.6) / 3)

    def test_the_first_day_of_the_year_uses_the_last_inventory_of_the_year_before(self, catalog):
        new_year = datetime.date(2027, 1, 1)
        fill(catalog, new_year - datetime.timedelta(days=1), inventory=1000)
        fill(catalog, new_year, {slop.FUEL_OIL: 30}, inventory=1100)
        report = slop.build_report(new_year)
        assert report.lines[1].day == pytest.approx(130)
        assert report.lines[1].year.total == pytest.approx(130)

    def test_the_detail_has_a_row_per_day_of_the_month(self, november_16):
        report = slop.build_report(DAY)
        assert [d for d, _ in report.detail_days] == [datetime.date(2026, 11, n) for n in range(1, 17)]
        last_day, values, unbalanced = report.detail_rows()[-1]
        assert values[0] == 32315.6 and not unbalanced
        assert report.detail_rows()[-2][2]  # the 15th does not close

    def test_the_month_chart_draws_the_window_and_breaks_on_missing_days(self, november_16):
        figures = slop.build_report(DAY).figures
        inventory = figures["month_inventory"].chart
        assert [limit["values"] for limit in inventory["limits"]] == [[25000]]
        assert len(inventory["series"][0]["data"]) == 3
        assert inventory["gap"] == 1.5 * 86400
        assert figures["origins"].chart["values"] == [185.15, 0.0, 0.0, 0.0, pytest.approx(93.57)]
        assert round(sum(figures["origins"].chart["shares"])) == 100


class TestNumbers:
    def test_thousands_and_decimal_comma(self):
        assert slop.amount(32315.6) == "32.315,60"
        assert slop.amount(-159.03) == "-159,03"
        assert slop.amount(25000, 0) == "25.000"
        assert slop.amount(-2.5e-12) == "0,00"
        assert slop.amount(None) == ""


class TestPage:
    def test_by_default_yesterday(self, engineer_client, catalog):
        response = engineer_client.get(reverse("slop_report"))
        assert response.status_code == 200
        assert response.context["report"].day == timezone.localdate() - datetime.timedelta(days=1)

    def test_the_day_chosen_never_after_today(self, engineer_client, november_16):
        assert engineer_client.get(reverse("slop_report"), {"dia": DAY.isoformat()}).context["report"].day == DAY
        future = engineer_client.get(reverse("slop_report"), {"dia": "2100-01-01"})
        assert future.context["report"].day == timezone.localdate()
        assert future.context["next_day"] is None
        wrong = engineer_client.get(reverse("slop_report"), {"dia": "2026-13-40"})
        assert wrong.context["report"].day == timezone.localdate() - datetime.timedelta(days=1)

    def test_the_page_shows_the_numbers_and_the_balance(self, engineer_client, november_16):
        page = engineer_client.get(reverse("slop_report"), {"dia": BEFORE.isoformat()}).content.decode()
        assert "32.474,63" in page and "-92,91" in page
        assert "No cuadra" in page and "-1,80" in page
        assert "fuera de la ventana" in page

    def test_every_chart_is_downloaded_or_copied_as_an_image_and_exported_to_excel(self, engineer_client, november_16):
        page = engineer_client.get(reverse("slop_report"), {"dia": DAY.isoformat()}).content.decode()
        assert page.count('<figure class="grafica"') == 5  # the bars of the day and four lines
        assert page.count("data-download>Descargar imagen</button>") == 5
        assert page.count("data-copy hidden>Copiar imagen</button>") == 5
        assert page.count(">Exportar a Excel</a>") == 5 and ">Exportar informe a Excel</a>" in page  # decided on 2026-12-03

    def test_the_excel_of_the_bars_and_of_the_days_of_the_month(self, engineer_client, november_16):
        query = {"dia": DAY.isoformat(), "excel": "grafica-slop-origen"}
        response = engineer_client.get(reverse("slop_report"), query)
        assert response["Content-Disposition"].endswith('filename="slop_origen_2026-11-16.xlsx"')
        rows = workbook_rows(response)
        assert rows[0][0] == "Recuperado de SLOP por origen (bbl) · 2026-11-16"
        assert rows[2] == (None, "bbl", "% del total")
        assert rows[3][:2] == ("Sep Sur", 185.15) and rows[7][0] == "Plantas"
        rows = workbook_rows(engineer_client.get(reverse("slop_report"), {**query, "excel": "grafica-slop-mes-inventario"}))
        assert rows[2] == ("Fecha", "Inventario")  # daily values: no hour
        assert [row[0].day for row in rows[3:19]] == list(range(1, 17))  # every day of the month up to the 16th
        assert rows[-1][0] == "Ventana del inventario: 25.000 bbl"

    def test_missing_variables_are_announced(self, engineer_client, november_16):
        variable = Variable.objects.get(parameter__code="Lodos entregados", point__code="SE-3060")
        Measurement.objects.filter(variable=variable).delete()
        CaptureForm.objects.get(name="SLOP").items.filter(variable=variable).delete()
        variable.delete()
        page = engineer_client.get(reverse("slop_report"), {"dia": DAY.isoformat()}).content.decode()
        assert "Faltan en el catálogo" in page and "SE-3060 · Lodos entregados" in page

    def test_the_excel_has_the_report_and_the_detail(self, engineer_client, november_16):
        response = engineer_client.get(reverse("slop_export"), {"dia": DAY.isoformat()})
        assert response.status_code == 200
        assert response["Content-Disposition"].endswith('slop_2026-11-16.xlsx"')
        book = load_workbook(io.BytesIO(b"".join(response.streaming_content)))
        assert book.sheetnames == ["Informe del día", "Detalle del mes"]
        rows = list(book["Informe del día"].iter_rows(values_only=True))
        production = next(row for row in rows if row[0] == "Producción de SLOP (neta)")
        assert production[1] == pytest.approx(-159.03) and production[2] == pytest.approx(-92.91)
        detail = list(book["Detalle del mes"].iter_rows(values_only=True))
        assert len(detail) == 1 + 16 + 2  # header, the days, total and mean


class TestImport:
    def test_the_slop_table_uses_its_own_map_though_it_is_also_called_tabla1(self, tmp_path, catalog, admin_user):
        maps = tmp_path / "maps"
        write_map(maps, "Tabla1", [["Fecha", "date", "", "", "", "", "", ""]])  # table 1's
        write_map(maps, "Tabla1@Entrada Datos", [
            ["DIA", "date", "", "", "", "", "", ""],
            ["SLOP INVENTARIO ", "import", "Tanques de SLOP", "Inventario SLOP", "ROMSS", "day", "", ""],
            ["ENTRE COMBUS", "import", "Combustóleo", "SLOP entregado", "ROMSS", "day", "", ""],
        ])
        workbook = write_workbook(tmp_path / "slop.xlsx", {("Entrada Datos", "Tabla1"): [
            ["DIA", "SLOP INVENTARIO ", "ENTRE COMBUS"],
            [datetime.datetime(2026, 7, 18), 28636.16, 0],
            [datetime.datetime(2026, 7, 19), 29228.45, -7.89],  # a negative movement: a ROMSS correction
            [datetime.datetime(2026, 7, 20), -5, 0],  # a negative inventory: suspect
        ]})
        [batch] = import_workbook(workbook, admin_user, maps_dir=maps, now=NOW + datetime.timedelta(days=60))
        assert batch.counts["imported"] == 6 and batch.counts["suspect"] == 1
        fuel = Measurement.objects.filter(variable=catalog[slop.FUEL_OIL.key]).order_by("taken_at")
        assert [(m.value, m.suspect, m.time_precision) for m in fuel] == [(0, False, "day"), (-7.89, False, "day"), (0, False, "day")]
        assert Measurement.objects.get(variable=catalog[slop.INVENTORY.key], value=-5).suspect
