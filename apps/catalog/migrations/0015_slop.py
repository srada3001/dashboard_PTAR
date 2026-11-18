"""The SLOP catalog of docs/REQUISITOS.md §7.4 (decided on 2026-11-18): the daily SLOP movements
of ROMSS, in barrels, and the «SLOP» capture form that the shift board operators fill in.

It creates what is missing, never changes what exists:
- the source ROMSS, the zone «SLOP», the points and the six parameters (bbl, never below 0);
- the 24 daily variables, one per data column of «Entrada Datos» of the SLOP workbook;
- the «SLOP» capture form, in four sections;
- the inventory window, 25,000 bbl, as an operating limit.
«Sep Sur» (SE-3010, SE-3020 and SE-3030) and «Topping» (U-150, U-200, U-250, U-2000 and U-2100)
are one point each, because ROMSS gives one value for the whole group. Sep Norte and Sep Balance
use the points SE-3050 and SE-3060. Like the other data migrations, nothing happens on a database
without a catalog (a new one, or the tests'): there the historical import creates it.
"""

from django.db import migrations

SOURCE = ("ROMSS", "Movimientos de la refinería", "Movimientos diarios de SLOP, en barriles (REQUISITOS.md §7.4).")
AREA = ("SLOP", 7)
WINDOW = 25000

# (code, description); these go in the zone «SLOP», in this order. SE-3050 and SE-3060 already exist.
POINTS = [
    ("Tanques de SLOP", "Inventario de SLOP"),
    ("U-2700", "UOP I"),
    ("U-4200", "UOP II"),
    ("U-550", "Orthoflow"),
    ("U-4700", "HDT"),
    ("U-2800", "Viscorreductora"),
    ("Topping", "U-150, U-200, U-250, U-2000 y U-2100: un solo valor en ROMSS"),
    ("D-3381", "Parafinas/Aromáticos"),
    ("Sep Sur", "SE-3010, SE-3020 y SE-3030: un solo valor en ROMSS"),
    ("U-4000", "Tratamiento de lodos (Tricanter)"),
    ("Combustóleo", "Destino del SLOP"),
    ("Gasóleo", "Destino del SLOP"),
]
EXISTING_POINTS = [("SE-3050", "Separador SE-3050"), ("SE-3060", "Separador SE-3060")]

# (code, name); all in barrels, two decimals, never below 0.
PARAMETERS = [
    ("Inventario SLOP", "Inventario de SLOP"),
    ("SLOP entregado", "SLOP entregado"),
    ("SLOP recibido", "SLOP recibido de plantas"),
    ("SLOP recuperado", "SLOP recuperado en colectores"),
    ("SLOP drenado", "SLOP drenado"),
    ("Lodos entregados", "Lodos entregados"),
]

# The «SLOP» form: (section, [(point, parameter)]), in the order of «Entrada Datos».
FORM = "SLOP"
SECTIONS = [
    ("Inventario", [("Tanques de SLOP", "Inventario SLOP")]),
    ("Entregas", [
        ("U-2700", "SLOP entregado"), ("U-4200", "SLOP entregado"), ("U-550", "SLOP entregado"),
        ("Combustóleo", "SLOP entregado"), ("Gasóleo", "SLOP entregado"),
    ]),
    ("Recibo de plantas", [
        ("U-2700", "SLOP recibido"), ("U-2800", "SLOP recibido"), ("U-4700", "SLOP recibido"), ("U-4200", "SLOP recibido"),
        ("U-550", "SLOP recibido"), ("Topping", "SLOP recibido"), ("D-3381", "SLOP recibido"),
    ]),
    ("Colectores", [
        ("Sep Sur", "SLOP recuperado"), ("Sep Sur", "SLOP drenado"), ("Sep Sur", "Lodos entregados"),
        ("SE-3050", "SLOP recuperado"), ("SE-3050", "SLOP drenado"), ("SE-3050", "Lodos entregados"),
        ("SE-3060", "SLOP recuperado"), ("SE-3060", "SLOP drenado"), ("SE-3060", "Lodos entregados"),
        ("U-4000", "SLOP recuperado"), ("U-4000", "SLOP drenado"),
    ]),
]


def find(model, field, value):
    return model.objects.filter(**{f"{field}__iexact": value}).first()


def create_slop(apps, schema_editor):
    Source = apps.get_model("catalog", "Source")
    ProcessArea = apps.get_model("catalog", "ProcessArea")
    SamplingPoint = apps.get_model("catalog", "SamplingPoint")
    Parameter = apps.get_model("catalog", "Parameter")
    Variable = apps.get_model("catalog", "Variable")
    CaptureForm = apps.get_model("catalog", "CaptureForm")
    CaptureFormVariable = apps.get_model("catalog", "CaptureFormVariable")
    Limit = apps.get_model("catalog", "Limit")
    if not Source.objects.exists():
        return

    code, name, description = SOURCE
    source = find(Source, "code", code) or Source.objects.create(code=code, name=name, description=description)
    area = find(ProcessArea, "name", AREA[0]) or ProcessArea.objects.create(name=AREA[0], order=AREA[1])
    for order, (code, name) in enumerate(POINTS, start=1):
        if not find(SamplingPoint, "code", code):
            SamplingPoint.objects.create(code=code, name=name, area=area, order=order)
    for code, name in EXISTING_POINTS:
        if not find(SamplingPoint, "code", code):
            SamplingPoint.objects.create(code=code, name=name, area=area, order=len(POINTS) + 1)
    for code, name in PARAMETERS:
        if not find(Parameter, "code", code):
            Parameter.objects.create(code=code, name=name, unit="bbl", decimals=2, physical_min=0)

    form = find(CaptureForm, "name", FORM)
    if form is None:
        form = CaptureForm.objects.create(name=FORM, source=source, schedule="daily")
    elif form.source_id != source.pk:
        form = None  # a form of another source with that name: it stays for a person to decide
    order = max(form.items.values_list("order", flat=True), default=0) if form else 0
    for section, keys in SECTIONS:
        for point_code, parameter_code in keys:
            point = find(SamplingPoint, "code", point_code)
            parameter = find(Parameter, "code", parameter_code)
            variable, _ = Variable.objects.get_or_create(
                point=point, parameter=parameter, source=source, defaults={"time_resolution": "daily"}
            )
            if form is not None and not form.items.filter(variable=variable).exists():
                order += 1
                CaptureFormVariable.objects.create(form=form, variable=variable, order=order, section=section)

    inventory = find(SamplingPoint, "code", "Tanques de SLOP")
    stock = find(Parameter, "code", "Inventario SLOP")
    if not Limit.objects.filter(point=inventory, parameter=stock, kind="operating").exists():
        Limit.objects.create(
            point=inventory, parameter=stock, kind="operating", max_value=WINDOW,
            reference="Tabla SLOP, «Entrada Datos»: «Ventana Inventario»",
        )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0014_nalco_is_ecolab")]

    operations = [migrations.RunPython(create_slop, migrations.RunPython.noop)]
