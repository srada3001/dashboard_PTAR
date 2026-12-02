"""SLOP movements may be negative (decided on 2026-11-18, docs/REQUISITOS.md §7.4 and §15): ROMSS
records its corrections that way, and with them the daily balance closes. The five movement
parameters lose their physical minimum of 0; the inventory keeps it.

Only a minimum of exactly 0 is removed, so a value the administrator set in the admin stays. The
historical values that were imported as suspect keep their mark: the administrator writes them again
in the capture, which leaves who and why in their history.
"""

from django.db import migrations

MOVEMENTS = ["SLOP entregado", "SLOP recibido", "SLOP recuperado", "SLOP drenado", "Lodos entregados"]


def allow_negative_movements(apps, schema_editor):
    Parameter = apps.get_model("catalog", "Parameter")
    for code in MOVEMENTS:
        Parameter.objects.filter(code__iexact=code, physical_min=0).update(physical_min=None)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0015_slop")]

    operations = [migrations.RunPython(allow_negative_movements, migrations.RunPython.noop)]
