"""The ICAV charts: weeks from Wednesday to Tuesday, daily means, configuration and the Excel of each chart (docs/REQUISITOS.md §7.3)."""

import datetime
import importlib
import json
import re

import pytest
from django.apps import apps as django_apps
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Limit, Parameter, SamplingPoint, Source, Variable
from apps.core.models import AuditEntry
from apps.dashboards import weekly
from apps.dashboards.charts import epoch
from apps.dashboards.models import MAX_POINTS, WeeklyChart, WeeklyChartVariable
from apps.measurements.models import TimePrecision

from .test_dashboards import at, measure, workbook_rows

pytestmark = pytest.mark.django_db

WEDNESDAY = datetime.date(2026, 10, 21)
TUESDAY = datetime.date(2026, 10, 27)


def day(n):
    """The n-th day of the week (0: Wednesday)."""
    return WEDNESDAY + datetime.timedelta(days=n)


@pytest.fixture
def labviewer(db):
    return Source.objects.create(code="Labviewer", name="Laboratorio central")


@pytest.fixture
def phenols_lab(outlet, phenols, labviewer):
    return Variable.objects.create(point=outlet, parameter=phenols, source=labviewer)


@pytest.fixture
def chart(phenols_biota, phenols_lab):
    item = WeeklyChart.objects.create(title="Fenoles", order=1)
    WeeklyChartVariable.objects.create(chart=item, variable=phenols_biota, order=1)
    WeeklyChartVariable.objects.create(chart=item, variable=phenols_lab, order=2)
    return item


def only_panel(first_day=WEDNESDAY):
    [panel] = weekly.build_panels(first_day)
    return panel


def means(panel, series=0):
    """{day: [mean, count, how many with «<» or «>»]} of a series of the panel's chart."""
    return {datetime.datetime.fromtimestamp(t, datetime.UTC).date(): row for t, *row in panel.chart["series"][series]["data"]}


class TestWeeks:
    def test_a_week_goes_from_wednesday_to_tuesday(self):
        """Decided on 2026-12-02; until then, from Monday to Sunday."""
        assert WEDNESDAY.weekday() == 2 and TUESDAY.weekday() == 1
        assert weekly.week_start(WEDNESDAY) == WEDNESDAY
        assert weekly.week_start(day(5)) == WEDNESDAY  # Monday
        assert weekly.week_start(TUESDAY) == WEDNESDAY
        assert weekly.week_start(WEDNESDAY - datetime.timedelta(days=1)) == WEDNESDAY - weekly.WEEK  # the Tuesday before

    def test_by_default_the_last_week_that_is_over(self):
        assert weekly.last_full_week(day(7)) == WEDNESDAY  # on the next Wednesday
        assert weekly.last_full_week(TUESDAY) == WEDNESDAY - weekly.WEEK  # on Tuesday the week is not over

    def test_the_page_shows_the_week_of_the_day_chosen(self, engineer_client, chart):
        response = engineer_client.get(reverse("weekly_charts"), {"semana": day(5).isoformat()})
        assert response.context["first_day"] == WEDNESDAY and response.context["last_day"] == TUESDAY
        assert response.context["previous_week"] == WEDNESDAY - weekly.WEEK
        assert response.context["next_week"] == WEDNESDAY + weekly.WEEK
        html = response.content.decode()
        assert "Del miércoles 2026-10-21 al martes 2026-10-27" in html

    def test_a_wrong_or_future_day_falls_back(self, engineer_client, chart):
        today = timezone.localdate()
        wrong = engineer_client.get(reverse("weekly_charts"), {"semana": "2026-13-40"})
        assert wrong.context["first_day"] == weekly.last_full_week(today)
        future = engineer_client.get(reverse("weekly_charts"), {"semana": "2100-01-01"})
        assert future.context["first_day"] == weekly.week_start(today)
        assert future.context["next_week"] is None


class TestDailyMeans:
    def test_one_value_per_day_the_mean_of_its_measurements(self, chart, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        measure(phenols_biota, admin_user, at(WEDNESDAY, 16), 0.3)
        assert means(only_panel()) == {WEDNESDAY: [pytest.approx(0.2), 2, 0]}

    def test_only_the_days_from_wednesday_to_tuesday(self, chart, phenols_biota, admin_user):
        """From the start of Wednesday to the end of Tuesday."""
        measure(phenols_biota, admin_user, at(WEDNESDAY - datetime.timedelta(days=1), 23, 59), 9)  # Tuesday before
        measure(phenols_biota, admin_user, at(WEDNESDAY, 0), 1)
        measure(phenols_biota, admin_user, at(TUESDAY, 23, 59), 2)
        measure(phenols_biota, admin_user, at(day(7), 0), 9)  # next Wednesday
        panel = only_panel()
        assert {d: row[0] for d, row in means(panel).items()} == {WEDNESDAY: 1, TUESDAY: 2}
        assert panel.days[0] == WEDNESDAY and panel.days[-1] == TUESDAY and len(panel.days) == 7

    def test_a_sample_known_only_by_its_day_counts_in_that_day(self, chart, phenols_lab, admin_user):
        measure(phenols_lab, admin_user, at(day(2)), 0.15, precision=TimePrecision.DAY)
        panel = only_panel()
        assert [s["name"] for s in panel.chart["series"]] == ["BA-4010 · Labviewer"]
        assert list(means(panel)) == [day(2)]

    def test_qualified_values_count_as_their_number_and_are_marked(self, chart, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1, qualifier="<")
        measure(phenols_biota, admin_user, at(WEDNESDAY, 16), 0.3)
        assert means(only_panel()) == {WEDNESDAY: [pytest.approx(0.2), 2, 1]}

    def test_suspect_values_are_left_out(self, chart, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        measure(phenols_biota, admin_user, at(WEDNESDAY, 16), 73, suspect=True)
        assert means(only_panel()) == {WEDNESDAY: [pytest.approx(0.1), 1, 0]}

    def test_a_day_without_data_is_a_gap_not_a_value(self, chart, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        measure(phenols_biota, admin_user, at(day(2), 7), 0.2)
        panel = only_panel()
        assert list(means(panel)) == [WEDNESDAY, day(2)]  # nothing on Thursday
        assert panel.chart["gap"] is not None  # charts.js breaks the line at a missing day

    def test_series_without_data_are_listed_apart(self, chart, phenols_biota, phenols_lab, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        panel = only_panel()
        assert [s["name"] for s in panel.chart["series"]] == ["BA-4010 · BIOTA"]
        assert panel.stale == [phenols_lab]

    def test_no_data_at_all_is_no_chart(self, chart):
        panel = only_panel()
        assert panel.chart["series"] == [] and len(panel.stale) == 2


class TestChart:
    def test_the_axis_spans_the_week_and_draws_daily_means(self, chart, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        data = only_panel().chart
        assert (data["start"], data["end"], data["period"]) == (epoch(WEDNESDAY) - weekly.MARGIN, epoch(TUESDAY) + weekly.MARGIN, "day")
        assert data["series"][0]["data"][0][:2] == [epoch(WEDNESDAY), 0.1]

    def test_color_is_the_point_and_shape_the_source(self, chart, phenols_biota, phenols_lab, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        measure(phenols_lab, admin_user, at(WEDNESDAY), 0.12, precision=TimePrecision.DAY)
        data = only_panel().chart
        assert [p["code"] for p in data["points"]] == ["BA-4010"]
        assert {s["point"] for s in data["series"]} == {0}
        assert len({s["source"] for s in data["series"]}) == 2

    def test_several_parameters_share_the_chart_when_they_share_the_unit(self, outlet, biota, admin_user):
        nt = Parameter.objects.create(code="N total", name="Nitrógeno total", unit="mg/L")
        nh3 = Parameter.objects.create(code="N-NH3", name="Nitrógeno amoniacal", unit="mg/L")
        item = WeeklyChart.objects.create(title="Nitrógeno")
        for order, parameter in enumerate((nt, nh3)):
            variable = Variable.objects.create(point=outlet, parameter=parameter, source=biota)
            WeeklyChartVariable.objects.create(chart=item, variable=variable, order=order)
            measure(variable, admin_user, at(WEDNESDAY, 7), 50 + order)
        panel = only_panel()
        assert [p["code"] for p in panel.chart["parameters"]] == ["N total", "N-NH3"]
        assert [s["name"] for s in panel.chart["series"]] == ["N total · BA-4010 · BIOTA", "N-NH3 · BA-4010 · BIOTA"]

    def test_the_limit_in_force_is_drawn(self, chart, phenols_biota, outlet, phenols, admin_user):
        Limit.objects.create(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        [limit] = only_panel().chart["limits"]
        assert limit["values"] == [0.2]

    def test_as_in_the_report_full_dates_and_every_value_written(self, chart, phenols_biota, admin_user):
        """Decided on 2026-12-02: one label per day, "21/10/2026", and each mean over its marker."""
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        data = only_panel().chart
        assert data["days"] and data["fullDates"] and data["valueLabels"]


class TestPage:
    def test_the_chart_of_the_week_without_a_table(self, engineer_client, chart, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1)
        measure(phenols_biota, admin_user, at(WEDNESDAY, 16), 0.2)
        html = engineer_client.get(reverse("weekly_charts"), {"semana": WEDNESDAY.isoformat()}).content.decode()
        assert "Gráficas del ICAV" in html and "Fenoles" in html
        assert "Sin datos en la semana:" in html and "BA-4010 · Labviewer" in html
        # The values are written on the chart (decided on 2026-12-02): no table under it.
        assert "<table" not in html
        data = json.loads(re.search(r'<script id="grafica-icav-\d+" type="application/json">(.*?)</script>', html).group(1))
        assert data["period"] == "day" and data["valueLabels"]
        assert data["series"][0]["data"][0][1] == pytest.approx(0.15)  # the day's mean
        # Its image, downloaded or copied, with the dates as the chart writes them, and its Excel; no
        # Excel of the whole week (decided on 2026-12-03).
        assert 'data-image="icav_2026-10-21_fenoles.png"' in html
        assert 'data-image-title="Fenoles (mg/L) · semana del 21/10/2026 al 27/10/2026"' in html
        assert "data-download>Descargar imagen</button>" in html and "data-copy hidden>Copiar imagen</button>" in html
        assert html.count(">Exportar a Excel</a>") == 1 and f'excel=grafica-icav-{chart.pk}"' in html

    def test_the_menu_has_the_tab(self, engineer_client, chart):
        assert ">ICAV</a>" in engineer_client.get(reverse("important_variables")).content.decode()

    def test_without_configuration_it_says_where_to_set_it(self, admin_client):
        html = admin_client.get(reverse("weekly_charts")).content.decode()
        assert "No hay gráficas del ICAV configuradas." in html
        assert reverse("admin:dashboards_weeklychart_changelist") in html


class TestExport:
    def test_a_chart_alone_with_every_day_of_the_week(self, engineer_client, chart, phenols_biota, ph, outlet, biota, admin_user):
        """«Exportar a Excel» of a chart (decided on 2026-12-03): nothing of the other charts."""
        ph_biota = Variable.objects.create(point=outlet, parameter=ph, source=biota)
        WeeklyChartVariable.objects.create(chart=WeeklyChart.objects.create(title="pH", order=2), variable=ph_biota, order=1)
        measure(ph_biota, admin_user, at(WEDNESDAY, 7), 7.2)
        measure(phenols_biota, admin_user, at(WEDNESDAY, 7), 0.1, qualifier="<")
        measure(phenols_biota, admin_user, at(WEDNESDAY, 16), 0.3)
        query = {"semana": day(4).isoformat(), "excel": f"grafica-icav-{chart.pk}"}
        response = engineer_client.get(reverse("weekly_charts"), query)
        assert response["Content-Disposition"].endswith('filename="icav_2026-10-21_fenoles.xlsx"')
        rows = workbook_rows(response)
        assert rows[0][0] == "Fenoles (mg/L) · semana del 21/10/2026 al 27/10/2026"
        assert rows[2] == ("Día", "BA-4010 · BIOTA")  # its series with data, not the pH
        assert [row[0].date() for row in rows[3:10]] == [day(n) for n in range(7)]
        assert rows[3][1] == pytest.approx(0.2) and rows[4][1] is None  # Thursday: no data
        assert [row[0] for row in rows[11:]] == [
            "Promedios diarios.",
            "Promedios que incluyen valores con «<» o «>», que cuentan como su número (el peor caso): BA-4010 · BIOTA, 2026-10-21.",
        ]


class TestAdmin:
    def post(self, client, variables):
        data = {
            "title": "Prueba", "order": 1,
            "items-TOTAL_FORMS": str(len(variables)), "items-INITIAL_FORMS": "0",
        }
        for n, variable in enumerate(variables):
            data[f"items-{n}-variable"] = variable.pk
            data[f"items-{n}-order"] = n
        return client.post(reverse("admin:dashboards_weeklychart_add"), data)

    def test_a_chart_is_saved_and_audited(self, admin_client, phenols_biota, phenols_lab):
        response = self.post(admin_client, [phenols_biota, phenols_lab])
        assert response.status_code == 302
        assert WeeklyChart.objects.get().items.count() == 2
        entry = AuditEntry.objects.get(object_type="gráfica del ICAV")
        assert entry.changes["Serie de la gráfica «BA-4010 · Fenoles · BIOTA»"] == ["", "agregado"]

    def test_series_of_different_units_are_rejected(self, admin_client, phenols_biota, outlet, biota):
        temperature = Parameter.objects.create(code="Temperatura", name="Temperatura", unit="°C")
        other = Variable.objects.create(point=outlet, parameter=temperature, source=biota)
        response = self.post(admin_client, [phenols_biota, other])
        assert response.status_code == 200
        assert "comparten el eje" in response.content.decode()
        assert not WeeklyChart.objects.exists()

    def test_at_most_eight_points(self, admin_client, phenols, biota):
        variables = [
            Variable.objects.create(point=SamplingPoint.objects.create(code=f"P-{n}", name=f"P-{n}"), parameter=phenols, source=biota)
            for n in range(MAX_POINTS + 1)
        ]
        response = self.post(admin_client, variables)
        assert response.status_code == 200
        assert f"Hasta {MAX_POINTS} puntos" in response.content.decode()
        assert self.post(admin_client, variables[:MAX_POINTS]).status_code == 302


class TestInitialCharts:
    def test_they_are_created_from_the_catalog_once(self, phenols_biota, phenols_lab, outlet, phenols, labviewer):
        clarified = SamplingPoint.objects.create(code="BA-4010 clarificada", name="BA-4010 clarificada")
        lab_clarified = Variable.objects.create(point=clarified, parameter=phenols, source=labviewer)
        migration = importlib.import_module("apps.dashboards.migrations.0004_initial_weekly_charts")
        migration.create_weekly_charts(django_apps, None)
        migration.create_weekly_charts(django_apps, None)
        item = WeeklyChart.objects.get()  # only «Fenoles» has variables in this catalog
        assert item.title == "Fenoles"
        # BA-4010 · Labviewer is not in the chart: the pivot tables use «BA-4010 clarificada».
        assert [entry.variable for entry in item.items.all()] == [phenols_biota, lab_clarified]
