"""The reading views: windows, statistics, limits, gaps and suspect values (docs/REQUISITOS.md §7, §8)."""

import calendar
import datetime
import importlib
import io
import json
import re

import pytest
from django.apps import apps as django_apps
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.catalog.models import Limit, Parameter, SamplingPoint, Source, Variable
from apps.dashboards.charts import epoch
from apps.dashboards.models import ImportantVariable, ImportantVariableItem
from apps.dashboards.stats import LimitBook, Period, Sample, aggregate, describe, load_samples, within
from apps.measurements.models import Measurement, Origin, TimePrecision, period_start

pytestmark = pytest.mark.django_db

DAY = datetime.date(2026, 10, 19)  # a Monday


def at(day, hour=None, minute=0):
    """An aware instant in Bogotá; without an hour, the start of the day."""
    if hour is None:
        return period_start(day, TimePrecision.DAY)
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour, minute)))


def days_before(count, day=DAY):
    return day - datetime.timedelta(days=count)


def measure(variable, user, when, value, qualifier="", precision=TimePrecision.HOUR, suspect=False):
    return Measurement.objects.create(
        variable=variable, taken_at=when, time_precision=precision, value=value, qualifier=qualifier,
        suspect=suspect, origin=Origin.HISTORY, created_by=user,
    )


def sample(value, when=None, qualifier=""):
    return Sample(when or at(DAY, 8), TimePrecision.HOUR, value, qualifier)


@pytest.fixture
def entry(db):
    return SamplingPoint.objects.create(code="BA-4001", name="Entrada a la PTAR")


def card(title, variables, order=1):
    item = ImportantVariable.objects.create(title=title, order=order)
    for position, variable in enumerate(variables, start=1):
        ImportantVariableItem.objects.create(card=item, variable=variable, order=position)
    return item


@pytest.fixture
def phenols_card(phenols_biota):
    return card("Fenoles", [phenols_biota])


def page(client, **params):
    return client.get(reverse("important_variables"), params).content.decode()


def workbook_rows(response):
    """The rows of the Excel workbook of a chart («Exportar a Excel»): its only sheet."""
    assert response.status_code == 200
    book = load_workbook(io.BytesIO(b"".join(response.streaming_content)))
    assert book.sheetnames == ["Datos"]
    return list(book["Datos"].iter_rows(values_only=True))


class TestDescriptiveStatistics:
    def test_like_excel(self):
        d = describe([sample(v) for v in (1, 2, 3, 4, 10)])
        assert (d.n, d.mean, d.median, d.minimum, d.maximum) == (5, 4, 3, 1, 10)
        assert d.std == pytest.approx(3.5355339)  # STDEV.S
        assert d.p10 == pytest.approx(1.4)  # PERCENTILE.INC
        assert d.p90 == pytest.approx(7.6)

    def test_one_value_has_no_standard_deviation(self):
        d = describe([sample(7.4)])
        assert (d.n, d.mean, d.std, d.p10, d.p90) == (1, 7.4, None, 7.4, 7.4)

    def test_no_values_is_no_data(self):
        d = describe([])
        assert d.n == 0 and d.mean is None and d.maximum is None

    def test_qualified_values_count_as_the_worst_case(self):
        d = describe([sample(0.1, qualifier="<"), sample(0.3), sample(500, qualifier=">")])
        assert (d.minimum, d.maximum) == (0.1, 500)
        assert d.mean == pytest.approx(166.8)


class TestWindows:
    def test_seven_and_thirty_calendar_days_up_to_the_chosen_day(self, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(days_before(6)), 1, precision=TimePrecision.DAY)  # first of the 7
        measure(phenols_biota, admin_user, at(days_before(7), 23, 30), 2)  # the day before: only in the 30
        measure(phenols_biota, admin_user, at(DAY, 23, 30), 3)  # late on the last day
        measure(phenols_biota, admin_user, at(days_before(29)), 4, precision=TimePrecision.AM)  # first of the 30
        measure(phenols_biota, admin_user, at(days_before(30), 12), 5, precision=TimePrecision.PM)  # out
        measure(phenols_biota, admin_user, at(DAY + datetime.timedelta(days=1)), 6)  # after the last day
        loaded = load_samples([phenols_biota], days_before(29), DAY)[phenols_biota.pk]
        assert [s.value for s in loaded] == [4, 2, 1, 3]
        assert [s.value for s in within(loaded, days_before(6), DAY)] == [1, 3]

    def test_suspect_values_are_never_loaded(self, phenols_biota, admin_user):
        measure(phenols_biota, admin_user, at(DAY, 8), 0.2)
        measure(phenols_biota, admin_user, at(DAY, 9), 73, suspect=True)
        assert [s.value for s in load_samples([phenols_biota], DAY, DAY)[phenols_biota.pk]] == [0.2]


class TestLimits:
    def test_each_sample_is_checked_against_the_limit_in_force_on_its_date(self, outlet, phenols):
        old = Limit(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2, valid_to=days_before(5))
        new = Limit(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.5, valid_from=days_before(4))
        book = LimitBook([old, new])
        assert book.breaks(outlet.pk, sample(0.3, at(days_before(6), 8))) is True
        assert book.breaks(outlet.pk, sample(0.3, at(days_before(4), 8))) is False
        assert book.breaks(outlet.pk, sample(0.5, at(DAY, 8))) is False  # the limit itself complies

    def test_a_window_breaks_on_both_sides(self, outlet, ph):
        book = LimitBook([Limit(point=outlet, parameter=ph, kind=Limit.Kind.OPERATING, min_value=6.4, max_value=8.5)])
        assert [book.breaks(outlet.pk, sample(v)) for v in (6.3, 6.4, 7.5, 8.5, 8.6)] == [True, False, False, False, True]

    def test_without_a_limit_nothing_is_checked(self, outlet, entry, phenols):
        book = LimitBook([Limit(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)])
        assert book.breaks(entry.pk, sample(99)) is None
        result = book.exceedance(entry.pk, [sample(99)])
        assert (result.out, result.checked, result.percent) == (0, 0, None)

    def test_qualified_values_are_checked_as_the_worst_case(self, outlet, phenols):
        book = LimitBook([Limit(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)])
        result = book.exceedance(outlet.pk, [sample(0.1, qualifier="<"), sample(0.3, qualifier="<"), sample(0.15)])
        assert (result.out, result.checked, result.percent) == (1, 3, pytest.approx(100 / 3))


class TestAggregation:
    def test_means_by_day_week_and_month_in_bogota_time(self):
        samples = [
            sample(1, at(datetime.date(2026, 9, 30), 23)),  # 04:00 UTC on October 1st, still September 30th here
            sample(3, at(datetime.date(2026, 10, 13), 7)),  # Tuesday
            sample(5, at(datetime.date(2026, 10, 18), 16), qualifier="<"),  # Sunday, same week
            sample(7, at(DAY, 7)),  # Monday, next week
        ]
        assert [(b.start, b.mean) for b in aggregate(samples, Period.DAY)][0] == (datetime.date(2026, 9, 30), 1)
        weeks = aggregate(samples, Period.WEEK)
        assert [(b.start, b.mean, b.n, b.qualified) for b in weeks[1:]] == [
            (datetime.date(2026, 10, 12), 4, 2, 1), (DAY, 7, 1, 0),
        ]
        assert [(b.start, b.n) for b in aggregate(samples, Period.MONTH)] == [
            (datetime.date(2026, 9, 1), 1), (datetime.date(2026, 10, 1), 3),
        ]

    def test_days_without_values_have_no_mean(self):
        samples = [sample(1, at(days_before(3), 8)), sample(2, at(DAY, 8))]
        assert [b.start for b in aggregate(samples, Period.DAY)] == [days_before(3), DAY]


class TestChartData:
    def test_times_are_bogotas_wall_clock(self):
        assert epoch(at(DAY, 16)) == calendar.timegm((2026, 10, 19, 16, 0, 0))
        assert epoch(DAY) == calendar.timegm((2026, 10, 19, 0, 0, 0))


class TestImportantVariables:
    def test_last_value_extremes_and_means(self, admin_user, admin_client, phenols_card, phenols_biota):
        measure(phenols_biota, admin_user, at(days_before(20), 7), 0.9)  # only in the 30-day mean
        measure(phenols_biota, admin_user, at(days_before(2), 7), 0.1, qualifier="<")
        measure(phenols_biota, admin_user, at(DAY, 16), 0.3)
        measure(phenols_biota, admin_user, at(DAY, 7), 73, suspect=True)
        html = page(admin_client, end=DAY.isoformat())
        assert "BA-4010" in html and "BIOTA" in html
        assert "0,30" in html and "2026-10-19 16:00" in html  # the last valid value, with the parameter's decimals
        assert "0,10" in html  # minimum of 7 days: "<0,1" counts as 0.1
        assert "0,20" in html  # mean of 7 days
        assert "0,43" in html  # mean of 30 days
        table = html[html.index("<table"):html.index("</table>")]
        chart = json.loads(re.search(r'<script id="grafica-\d+" type="application/json">(.*?)</script>', html).group(1))
        assert "73" not in table  # the suspect value is neither in the table nor in the chart
        assert [row[1] for row in chart["series"][0]["data"]] == [0.9, 0.1, 0.3]

    def test_the_chart_downloads_as_an_image(self, admin_user, admin_client, phenols_card, phenols_biota):
        measure(phenols_biota, admin_user, at(DAY, 7), 0.1)
        html = page(admin_client, end=DAY.isoformat(), days=7)
        assert 'data-image="fenoles_2026-10-13_2026-10-19.png"' in html
        assert 'data-image-title="Fenoles (mg/L) · del 2026-10-13 al 2026-10-19"' in html
        # Beside it, a button copies the same image (charts.js shows it where the browser can copy images).
        assert "data-copy hidden>Copiar imagen</button>" in html and "data-download>Descargar imagen</button>" in html

    def test_the_chart_exports_its_data_to_excel(self, admin_user, admin_client, phenols_card, phenols_biota, outlet, phenols):
        """Decided on 2026-12-03: the page itself, with what it shows, asked for that chart alone."""
        Limit.objects.create(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)
        measure(phenols_biota, admin_user, at(DAY, 7), 0.1, qualifier="<")
        measure(phenols_biota, admin_user, at(DAY), 0.3, precision=TimePrecision.AM)
        measure(phenols_biota, admin_user, at(DAY, 9), 73, suspect=True)
        query = {"end": DAY.isoformat(), "days": 7}
        html = page(admin_client, **query)
        chart = f"grafica-{phenols_card.pk}"
        assert f'href="?end=2026-10-19&amp;days=7&amp;excel={chart}">Exportar a Excel</a>' in html
        response = admin_client.get(reverse("important_variables"), {**query, "excel": chart})
        assert response["Content-Disposition"] == 'attachment; filename="fenoles_2026-10-13_2026-10-19.xlsx"'
        rows = workbook_rows(response)
        assert rows[0][0] == "Fenoles (mg/L) · del 2026-10-13 al 2026-10-19"  # the title of its image
        assert rows[2] == ("Fecha", "Hora", "BA-4010 · BIOTA")
        # As the chart draws them: "<0,1" as 0.1, and without the suspect value.
        assert [(row[0].date(), row[1], row[2]) for row in rows[3:5]] == [(DAY, "a. m.", 0.3), (DAY, "07:00", 0.1)]
        assert [row[0] for row in rows[6:]] == [
            "Valores con «<» o «>», que cuentan como su número (el peor caso): BA-4010 · BIOTA, 2026-10-19 07:00 (<0,1).",
            "BA-4010 · Límite de vertimiento: ≤ 0,2 mg/L",
        ]

    def test_a_chart_that_is_not_on_the_page_is_not_found(self, admin_client, phenols_card):
        assert admin_client.get(reverse("important_variables"), {"excel": "grafica-0"}).status_code == 404

    def test_no_data_in_the_week_is_never_compliance(self, admin_user, admin_client, phenols_card, phenols_biota, outlet, phenols):
        Limit.objects.create(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)
        measure(phenols_biota, admin_user, at(days_before(10), 7), 0.1)
        html = page(admin_client, end=DAY.isoformat())
        assert "Sin datos" in html
        assert "0 de" not in html

    def test_values_outside_the_limit_are_flagged(self, admin_user, admin_client, phenols_card, phenols_biota, outlet, phenols):
        Limit.objects.create(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)
        measure(phenols_biota, admin_user, at(days_before(1), 7), 0.1)
        measure(phenols_biota, admin_user, at(DAY, 7), 0.5)
        html = page(admin_client, end=DAY.isoformat())
        assert "Fuera de límite</span>" in html
        assert "▲ 1 de 2" in html
        assert "Límite de vertimiento: ≤ 0,2 mg/L" in html

    def test_only_the_chosen_series_are_shown(self, admin_user, admin_client, phenols_card, phenols, biota, outlet, phenols_biota, ecolab):
        other = SamplingPoint.objects.create(code="SE-3010")
        measure(phenols_biota, admin_user, at(DAY, 7), 0.1)
        measure(Variable.objects.create(point=other, parameter=phenols, source=biota), admin_user, at(DAY, 7), 4.2)
        # Another source at the same point is not shown unless it is chosen too (decided on 2026-11-09).
        measure(Variable.objects.create(point=outlet, parameter=phenols, source=ecolab), admin_user, at(DAY, 9), 0.12)
        html = page(admin_client, end=DAY.isoformat())
        assert "BA-4010" in html and "BIOTA</span>" in html
        assert "SE-3010" not in html and "Ecolab</span>" not in html

    def test_a_card_may_have_several_parameters_with_the_same_unit(self, admin_user, admin_client, biota, entry, outlet):
        tss = Parameter.objects.create(code="SST", name="Sólidos suspendidos totales", unit="mg/L", decimals=1)
        ss = Parameter.objects.create(code="SS", name="Sólidos suspendidos", unit="mg/L", decimals=1)
        ecolab_tss = Variable.objects.create(point=entry, parameter=tss, source=biota)
        lab_ss = Variable.objects.create(point=outlet, parameter=ss, source=biota)
        card("Sólidos suspendidos totales", [ecolab_tss, lab_ss])
        measure(ecolab_tss, admin_user, at(DAY, 7), 120)
        measure(lab_ss, admin_user, at(DAY, 7), 18)
        html = page(admin_client, end=DAY.isoformat())
        assert ">Sólidos suspendidos totales</h3>" in html and "SST, SS · mg/L" in html
        assert "SST · BA-4001" in html and "SS · BA-4010" in html
        chart = json.loads(re.search(r'<script id="grafica-\d+" type="application/json">(.*?)</script>', html).group(1))
        assert len(chart["series"]) == 2

    def test_series_without_recent_data_go_to_the_footnote(self, admin_user, admin_client, phenols_card, phenols_biota):
        measure(phenols_biota, admin_user, at(days_before(60), 7), 0.1)
        html = page(admin_client, end=DAY.isoformat())
        assert "Sin datos en los últimos 30 días" in html
        assert f"último: {days_before(60).isoformat()} 07:00" in html

    def test_a_future_day_is_refused(self, admin_client, phenols_card):
        tomorrow = timezone.localdate() + datetime.timedelta(days=1)
        assert "No puede ser una fecha futura" in page(admin_client, end=tomorrow.isoformat())

    def test_old_data_is_offered(self, admin_user, admin_client, phenols_card, phenols_biota):
        old = timezone.localdate() - datetime.timedelta(days=12)
        measure(phenols_biota, admin_user, at(old, 7), 0.1)
        html = page(admin_client)
        assert f"el último es del {old.isoformat()}" in html
        assert f"?end={old.isoformat()}&amp;days=30" in html

    def test_without_configuration(self, admin_client, engineer_client):
        assert "No hay variables importantes configuradas" in page(admin_client)
        assert "Pídele al administrador" in page(engineer_client)


class TestImportantVariableAdmin:
    def post(self, client, variables):
        data = {"title": "Prueba", "order": 1, "items-TOTAL_FORMS": str(len(variables)), "items-INITIAL_FORMS": "0"}
        for n, variable in enumerate(variables):
            data[f"items-{n}-variable"] = variable.pk
            data[f"items-{n}-order"] = n
        return client.post(reverse("admin:dashboards_importantvariable_add"), data)

    def test_a_card_is_saved_and_audited(self, admin_client, phenols_biota):
        from apps.core.models import AuditEntry

        assert self.post(admin_client, [phenols_biota]).status_code == 302
        assert ImportantVariable.objects.get().items.count() == 1
        entry = AuditEntry.objects.get(object_type="variable importante")
        assert entry.changes["Serie de la tarjeta «BA-4010 · Fenoles · BIOTA»"] == ["", "agregado"]

    def test_at_most_eight_points_and_one_unit(self, admin_client, phenols, biota):
        variables = [
            Variable.objects.create(point=SamplingPoint.objects.create(code=f"P-{n}"), parameter=phenols, source=biota)
            for n in range(9)
        ]
        assert "Hasta 8 puntos" in self.post(admin_client, variables).content.decode()
        temperature = Parameter.objects.create(code="Temperatura", name="Temperatura", unit="°C")
        mixed = [variables[0], Variable.objects.create(point=variables[1].point, parameter=temperature, source=biota)]
        assert "la misma unidad" in self.post(admin_client, mixed).content.decode()
        assert self.post(admin_client, variables[:8]).status_code == 302


class TestImportantVariablesOf20261109:
    def test_the_cards_their_order_and_their_series(self, biota, ecolab, entry, outlet, phenols):
        labviewer = Source.objects.create(code="Labviewer", name="Laboratorio central")
        ph = Parameter.objects.create(code="pH", name="pH")
        discharge = SamplingPoint.objects.create(code="BA-4010 vertimiento")
        ph_ecolab = Variable.objects.create(point=entry, parameter=ph, source=ecolab)
        ph_biota = Variable.objects.create(point=entry, parameter=ph, source=biota)  # left out of pH
        phenols_biota = Variable.objects.create(point=outlet, parameter=phenols, source=biota)
        phenols_lab = Variable.objects.create(point=discharge, parameter=phenols, source=labviewer)
        old = card("pH", [ph_ecolab, ph_biota], order=3)
        migration = importlib.import_module("apps.dashboards.migrations.0006_important_variables_2026_11_09")
        migration.configure(django_apps, None)
        migration.configure(django_apps, None)
        cards = {c.title: [item.variable for item in c.items.all()] for c in ImportantVariable.objects.all()}
        assert list(cards) == ["pH", "Fenoles"]  # in the decided order; the rest have no variables here
        assert ImportantVariable.objects.get(title="pH").pk == old.pk and cards["pH"] == [ph_ecolab]
        assert cards["Fenoles"] == [phenols_biota, phenols_lab]


class TestExplorer:
    def query(self, parameters, points, sources=None, number=1, **extra):
        """One block per parameter (p1-, p2-… from `number`), all at the same points and sources."""
        parameters = parameters if isinstance(parameters, list) else [parameters]
        data = dict(extra)
        for n, parameter in enumerate(parameters, start=number):
            data[f"p{n}-parameter"] = parameter.pk
            data[f"p{n}-points"] = [p.pk for p in points]
            if sources:
                data[f"p{n}-sources"] = sources
        return data

    def test_statistics_per_series(self, admin_user, engineer_client, phenols_biota, phenols, outlet):
        for hour, value in enumerate((1, 2, 3, 4, 10), start=7):
            measure(phenols_biota, admin_user, at(DAY, hour), value)
        measure(phenols_biota, admin_user, at(DAY, 20), 73, suspect=True)
        html = engineer_client.get(reverse("explorer"), self.query(phenols, [outlet], start=DAY, end=DAY)).content.decode()
        for shown in ("4,00", "3,00", "1,00", "10,00", "3,54", "1,40", "7,60"):
            assert shown in html
        assert "1 dudoso sin revisar, excluido" in html
        assert "Sin límite" in html

    def test_each_chart_downloads_as_an_image(self, admin_user, engineer_client, phenols_biota, phenols, outlet, biota):
        cod = Parameter.objects.create(code="DQO", name="Demanda química de oxígeno", unit="mg/L")
        measure(phenols_biota, admin_user, at(DAY, 7), 0.1)
        measure(Variable.objects.create(point=outlet, parameter=cod, source=biota), admin_user, at(DAY, 7), 80)
        html = engineer_client.get(reverse("explorer"), self.query([phenols, cod], [outlet], start=DAY, end=DAY)).content.decode()
        assert 'data-image="fenoles-dqo_2026-10-19_2026-10-19.png"' in html  # one chart: same unit
        assert 'data-image-title="Fenoles, DQO (mg/L) · del 2026-10-19 al 2026-10-19"' in html
        assert html.count("data-copy hidden>Copiar imagen</button>") == 1

    def test_percent_outside_the_limit(self, admin_user, engineer_client, phenols_biota, phenols, outlet):
        Limit.objects.create(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)
        for hour, value in enumerate((0.1, 0.3, 0.15, 0.25), start=7):
            measure(phenols_biota, admin_user, at(DAY, hour), value)
        html = engineer_client.get(reverse("explorer"), self.query(phenols, [outlet], start=DAY, end=DAY)).content.decode()
        assert "▲ 50,0 %" in html and "2 de 4" in html

    def test_no_samples_is_no_data(self, engineer_client, phenols_biota, phenols, outlet):
        html = engineer_client.get(reverse("explorer"), self.query(phenols, [outlet], start=DAY, end=DAY)).content.decode()
        assert "Sin datos" in html
        assert "0 %" not in html

    def test_points_are_required_and_at_most_eight(self, engineer_client, phenols, biota):
        points = [SamplingPoint.objects.create(code=f"P-{i}") for i in range(9)]
        for point in points:
            Variable.objects.create(point=point, parameter=phenols, source=biota)
        html = engineer_client.get(reverse("explorer"), self.query(phenols, [])).content.decode()
        assert "Elige al menos un punto" in html
        html = engineer_client.get(reverse("explorer"), self.query(phenols, points)).content.decode()
        assert "Elige hasta 8 puntos" in html

    def test_only_the_parameters_points_and_sources_are_offered(self, engineer_client, phenols_biota, phenols, ph, ecolab):
        other = SamplingPoint.objects.create(code="SE-3010")
        Variable.objects.create(point=other, parameter=ph, source=ecolab)
        html = engineer_client.get(reverse("explorer_options"), {"prefix": "p1", "p1-parameter": phenols.pk}).content.decode()
        assert "BA-4010" in html and "BIOTA" in html
        assert "SE-3010" not in html and "Ecolab" not in html
        assert "Elige al menos un punto" not in html  # just chosen: not an error yet

    def test_the_chosen_sources_filter_the_series(self, admin_user, engineer_client, phenols_biota, phenols, outlet, ecolab):
        ecolab_phenols = Variable.objects.create(point=outlet, parameter=phenols, source=ecolab)
        measure(phenols_biota, admin_user, at(DAY, 7), 0.1)
        measure(ecolab_phenols, admin_user, at(DAY, 7), 0.2)
        query = self.query(phenols, [outlet], start=DAY, end=DAY, sources=[ecolab.pk])
        html = engineer_client.get(reverse("explorer"), query).content.decode()
        assert "Ecolab</span>" in html and "BIOTA</span>" not in html

    def test_long_ranges_are_aggregated_automatically(self, engineer_client, phenols_biota, phenols, outlet):
        query = self.query(phenols, [outlet], start=days_before(365), end=DAY)
        html = engineer_client.get(reverse("explorer"), query).content.decode()
        assert "gráfica con promedios diarios (automático)" in html

    def test_a_parameter_is_required(self, engineer_client, phenols_biota):
        html = engineer_client.get(reverse("explorer"), {"start": DAY, "end": DAY}).content.decode()
        assert "Elige un parámetro." in html

    def test_parameters_with_the_same_unit_share_a_chart(self, admin_user, engineer_client, phenols_biota, phenols, ph, outlet, biota):
        cod = Parameter.objects.create(code="DQO", name="Demanda química de oxígeno", unit="mg/L")
        cod_biota = Variable.objects.create(point=outlet, parameter=cod, source=biota)
        ph_biota = Variable.objects.create(point=outlet, parameter=ph, source=biota)
        for variable, value in ((phenols_biota, 0.1), (cod_biota, 120), (ph_biota, 7.2)):
            measure(variable, admin_user, at(DAY, 7), value)
        response = engineer_client.get(reverse("explorer"), self.query([cod, phenols, ph], [outlet], start=DAY, end=DAY))
        charts = response.context["exploration"].charts
        assert [(c.unit, [p.code for p in c.parameters]) for c in charts] == [("mg/L", ["DQO", "Fenoles"]), ("", ["pH"])]
        shared = charts[0].figure.chart
        assert [s["name"] for s in shared["series"]] == ["DQO · BA-4010 · BIOTA", "Fenoles · BA-4010 · BIOTA"]
        assert [p["dash"] for p in shared["parameters"]] == [[], [2, 3]]  # each parameter, its own line
        assert [s["name"] for s in charts[1].figure.chart["series"]] == ["BA-4010 · BIOTA"]  # alone: as before
        html = response.content.decode()
        assert 'data-parameter="1"' in html and 'data-group="explorador"' in html
        assert "DQO · BA-4010" in html  # the shared chart's table names the parameter

    def test_each_parameter_has_its_own_points(self, admin_user, engineer_client, phenols_biota, phenols, ph, outlet, entry, biota):
        ph_entry = Variable.objects.create(point=entry, parameter=ph, source=biota)
        ph_outlet = Variable.objects.create(point=outlet, parameter=ph, source=biota)
        for variable in (phenols_biota, ph_entry, ph_outlet):
            measure(variable, admin_user, at(DAY, 7), 1)
        query = {**self.query([phenols], [outlet], start=DAY, end=DAY), **self.query([ph], [entry], number=2)}
        exploration = engineer_client.get(reverse("explorer"), query).context["exploration"]
        variables = [result.variable for chart in exploration.charts for result in chart.results]
        assert {(v.parameter.code, v.point.code) for v in variables} == {("Fenoles", "BA-4010"), ("pH", "BA-4001")}

    def test_blocks_keep_their_order_and_empty_ones_are_ignored(self, engineer_client, phenols_biota, phenols, ph, outlet, biota):
        Variable.objects.create(point=outlet, parameter=ph, source=biota)
        # pH first, then phenols, and a block added but left on «Elige un parámetro».
        query = {**self.query([ph, phenols], [outlet], start=DAY, end=DAY), "p3-parameter": ""}
        response = engineer_client.get(reverse("explorer"), query)
        assert [c.parameters[0].code for c in response.context["exploration"].charts] == ["pH", "Fenoles"]
        html = response.content.decode()
        assert re.findall(r'<option value="(\d+)" selected>', html) == [str(ph.pk), str(phenols.pk)]
        assert 'name="p3-parameter"' not in html
        assert 'name="p__n__-parameter"' in html and "Añadir parámetro" in html  # the block «Añadir parámetro» copies

    def test_a_new_page_has_one_empty_block(self, engineer_client, phenols_biota):
        html = engineer_client.get(reverse("explorer")).content.decode()
        assert 'name="p1-parameter"' in html and 'name="p2-parameter"' not in html
        assert not re.search(r'<option value="\d+" selected>', html)
        assert "Elige un parámetro." not in html  # not an error before asking

    def test_a_parameter_goes_in_one_block(self, engineer_client, phenols_biota, phenols, outlet):
        html = engineer_client.get(reverse("explorer"), self.query([phenols, phenols], [outlet])).content.decode()
        assert "Ese parámetro ya está en otro bloque" in html
        assert "Exportar a Excel" not in html

    def test_the_limits_go_with_their_parameter_and_its_points(self, engineer_client, phenols_biota, phenols, outlet, entry, biota):
        cod = Parameter.objects.create(code="DQO", name="DQO", unit="mg/L")
        Variable.objects.create(point=outlet, parameter=cod, source=biota)
        Variable.objects.create(point=entry, parameter=cod, source=biota)
        Limit.objects.create(point=outlet, parameter=phenols, kind=Limit.Kind.DISCHARGE, max_value=0.2)
        Limit.objects.create(point=entry, parameter=phenols, kind=Limit.Kind.DESIGN, max_value=4)  # phenols are not asked there
        query = {**self.query([cod], [outlet, entry], start=DAY, end=DAY), **self.query([phenols], [outlet], number=2)}
        [limit] = engineer_client.get(reverse("explorer"), query).context["exploration"].charts[0].figure.chart["limits"]
        assert limit["parameter"] == 1 and limit["text"].startswith("Fenoles · BA-4010")

    def test_the_options_of_a_block(self, engineer_client, phenols_biota, phenols, ph, ecolab):
        other = SamplingPoint.objects.create(code="SE-3010")
        Variable.objects.create(point=other, parameter=ph, source=ecolab)
        html = engineer_client.get(reverse("explorer_options"), {"prefix": "p2", "p2-parameter": ph.pk}).content.decode()
        assert f'name="p2-points" value="{other.pk}"' in html and 'name="p2-sources"' in html
        assert "BA-4010" not in html and "BIOTA" not in html

    def test_each_chart_exports_its_own_data_and_the_page_nothing_else(self, admin_user, engineer_client, phenols_biota, phenols, ph, outlet, biota):
        """Decided on 2026-12-03: no «Exportar a Excel» of the whole page, one per chart."""
        ph_biota = Variable.objects.create(point=outlet, parameter=ph, source=biota)
        measure(phenols_biota, admin_user, at(DAY, 7), 0.1)
        measure(ph_biota, admin_user, at(DAY, 7), 7.2)
        query = self.query([phenols, ph], [outlet], start=DAY, end=DAY)
        html = engineer_client.get(reverse("explorer"), query).content.decode()
        assert html.count(">Exportar a Excel</a>") == 2
        response = engineer_client.get(reverse("explorer"), {**query, "excel": "grafica-explorador-2"})
        assert response["Content-Disposition"] == 'attachment; filename="ph_2026-10-19_2026-10-19.xlsx"'
        rows = workbook_rows(response)
        assert rows[0][0] == "pH · del 2026-10-19 al 2026-10-19"
        assert rows[2] == ("Fecha", "Hora", "BA-4010 · BIOTA") and len(rows) == 4  # only the pH
        assert (rows[3][0].date(), rows[3][1], rows[3][2]) == (DAY, "07:00", 7.2)

    def test_an_invalid_query_shows_the_form_instead_of_a_file(self, engineer_client, phenols_biota, phenols):
        response = engineer_client.get(reverse("explorer"), {"p1-parameter": phenols.pk, "excel": "grafica-explorador-1"})
        assert "Elige al menos un punto" in response.content.decode()


class TestCapturerReadsNothing:
    def test_explorer_data_is_forbidden(self, capturer_client, phenols_biota, phenols, outlet):
        response = capturer_client.get(reverse("explorer_options"), {"p1-parameter": phenols.pk, "p1-points": [outlet.pk]})
        assert response.status_code == 403
