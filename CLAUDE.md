# Dashboard PTAR

**Dashboard PTAR** (repositorio `dashboard_PTAR`) es la aplicación web interna que reúne los datos de calidad y de operación de la PTAR de la Refinería de Barrancabermeja (Ecopetrol). Recibe los datos del laboratorio central (Labviewer), de BIOTA y Ecolab (antes Nalco). Reemplaza los Excel que hoy se editan a mano: valida los datos al ingresarlos, los guarda en un formato único y ofrece vistas de tendencias. Es una herramienta más de RefinIA (`refinia-portal`).

**La especificación completa está en [docs/REQUISITOS.md](docs/REQUISITOS.md). Léela antes de proponer o implementar cualquier cambio de alcance, de modelo de datos o de reglas.** Las decisiones abiertas están en su §15: no las des por resueltas; si una tarea depende de una, pregunta.

## Estado
- Fase 0 hecha y desplegada: proyecto base, usuarios con roles y ámbitos, login con bloqueo, catálogos y límites en el admin con registro de auditoría, estética RefinIA, pantallas por rol.
- Producción: https://dashboard-ptar-248156452075.us-east1.run.app (servicio `dashboard-ptar`). Se despliega a mano con `scripts/gcp/deploy.sh`, como Avante, nunca con cada push: la base vive en el contenedor y un despliegue mientras alguien captura pierde esos cambios.
- Fase 1 (importación del histórico) implementada: mediciones con historial, catálogo inicial, mapeos e importación con informe. El histórico está importado en la base local y en producción (el respaldo del 2026-10-28 tiene 641.498 mediciones, hasta el 21 de octubre). El 2026-11-06 se importaron las versiones nuevas de las dos tablas (6.509 mediciones más, hasta el 6 de noviembre) sobre un respaldo de producción, sin las mediciones de prueba, y esa base reemplazó la de producción (648.006 mediciones; se conservaron las personas). El 2026-11-18 se importaron sobre un respaldo de producción las versiones nuevas de las dos tablas (4.495 mediciones, hasta el 17 de noviembre) y el SLOP, y esa base reemplazó la de producción (675.432 mediciones, réplica `db-20261118125520`; se conservaron las 33 personas y las capturas). Para futuras importaciones: partir de un respaldo de producción (`backup.sh`), no de la base local, para no perder personas ni capturas; importar en una copia con un settings propio que apunte a ella (no a `db.sqlite3`) y reemplazar solo si nadie guardó nada después del respaldo.
- Fase 2 (variables importantes y explorador) implementada y desplegada. Los puntos de cada variable importante son datos (admin); la configuración inicial la crea la migración `dashboards/0002`. Solo hay un límite cargado (fenoles en BA-4010); los demás de §8 los carga el administrador.
- Fase 3 (captura, historial y exportaciones) implementada; las decisiones del 2026-10-20 están en §15. Los formatos iniciales los crea la migración `catalog/0004` desde `import_maps/` (solo variables con datos desde octubre de 2025).
- **Pendiente al entrar en uso:** quitar la importación desde Excel (`apps/imports`, `import_maps/`, `import_history`); con ella desaparece el nombre «Nalco», que hoy solo queda para leer el Excel histórico (la fuente se llama Ecolab).
- Fase 4 (gráficas del ICAV, §7.3) implementada: las 8 gráficas semanales de «Graficas» de la tabla 2, de miércoles a martes (desde el 2026-12-02; antes, de lunes a domingo), como las del informe: la fecha completa en el eje («18/11/2026») y el valor escrito junto a cada punto, sin tabla debajo; la migración `dashboards/0004` crea la configuración inicial. La calificación del ICAV sigue pendiente (§15, pendiente 11).
- Fase 5 (informe diario de SLOP, §7.4) implementada y desplegada el 2026-11-18, con el histórico en producción. Reemplaza la hoja «Jefatura Turno» de la tabla SLOP; fuente ROMSS; en el SLOP, 0 es un valor. «Sep Sur» y «Topping» son un punto cada uno, porque ROMSS da un solo valor por grupo. La migración `catalog/0015` crea el catálogo, el formato «SLOP» y la ventana de 25.000 bbl. El histórico de «Entrada Datos» (25.224 mediciones, del 2024-01-01 al 2026-11-16) está importado en local y en producción. El formato «SLOP» todavía no está asignado a nadie. Los movimientos pueden ser negativos (correcciones de ROMSS, decidido el 2026-11-18): solo el inventario tiene mínimo físico 0 (migración `catalog/0016`).

## Stack
- Igual que Avante (`../avante`), que es la referencia de cómo se hace todo:
  - Python 3.14, Django 6 y `uv` (`pyproject.toml` y `uv.lock`; no hay `requirements.txt`).
  - SQLite, también en producción, replicado con Litestream.
  - Plantillas de Django + HTMX servido desde `static/js/`, sin CDN. Sin SPA.
- Gráficas con ECharts 5.6.0 servido localmente (`static/js/echarts.min.js`), la misma versión del dashboard U044.
- `openpyxl` para la importación del histórico y las exportaciones; `django-axes` para el bloqueo por intentos fallidos.
- Estética RefinIA: los tokens y la barra superior de `../refinia-portal/static/css/styles.css`, IBM Plex Sans y tema claro. Si la barra cambia allá, cambia aquí.
- Despliegue en Google Cloud:
  - Cloud Run, servicio `dashboard-ptar`, región `us-east1`, proyecto `project-76e49327-2ee1-47c7-861`.
  - Litestream → Cloud Storage, Cloud Build + Artifact Registry y Secret Manager.

## Convenciones
- Código, identificadores, commits y comentarios en **inglés**; interfaz y mensajes al usuario en **español**.
- Zona horaria `America/Bogota`. Los números se muestran con coma decimal; al capturar se acepta coma o punto.
- Configuración y secretos por variables de entorno, nunca en el código.
- Catálogos, límites y formatos de captura son **datos** (admin), no constantes en el código: añadir un punto, un parámetro o un límite no requiere programar.

## Reglas que no se deben romper
- **Los datos de la planta nunca van al repositorio:** ni Excel, ni CSV con valores, ni exportaciones, ni bases de datos. Los mapeos de importación (`import_maps/*.csv`) solo llevan encabezados.
- **Formato largo:** una medición es una variable (punto + parámetro + fuente) con fecha y hora, un valor numérico y un calificador opcional ("<" o ">"). Nunca una columna por variable.
- **No hay estados:** ND, FS, SB y similares significan que no se tiene un valor. Un dato que no hay (NaN) no se guarda: no hay fila.
- **Varias fuentes y varios puntos conviven** para la misma variable; ninguna fuente reemplaza a otra. La fuente es quien midió, no quien digitó.
- **Validación en el servidor:**
  - solo números (coma o punto decimal), opcionalmente con "<" o ">" delante;
  - si el parámetro tiene rango físico, fuera de él se rechaza; si la variable tiene rango habitual, fuera de él se pide confirmar;
  - **los rangos son opcionales:** la app tiene que funcionar sin ellos.
- **Historial:**
  - toda creación, corrección o borrado de una medición queda en el historial (valor anterior, quién, cuándo, motivo opcional);
  - el historial nunca se borra, una vez la plataforma esté en uso. Mientras se construye (decidido el 2026-11-09), el usuario puede pedir borrar del todo datos repetidos o de prueba, también de su historial; solo él lo decide, nunca Claude por su cuenta;
  - una sola medición por (variable, fecha y hora).
- **"Sin datos" nunca es "cumple"** en límites, indicadores ni en el análisis semanal.
- **Importación:**
  - "<10" se importa con su calificador; los demás valores no numéricos del histórico quedan como NaN (no se importan) y el informe los cuenta;
  - no se corrigen valores solos: los numéricos fuera del rango físico se importan marcados como dudosos, quedan fuera de las gráficas y de la estadística, y una persona decide;
  - lo que ya está en la base no se toca (otro valor se reporta) y lo que se borró en la app no vuelve: si el Excel trae justo el valor borrado, no se importa;
  - no se inventan horas: si la fuente solo da el día, se guarda sin hora. Excepción, BIOTA (decidido el 2026-11-09): muestrea a las 7 a. m. y 4 p. m., así que sus valores de solo el día y de a. m. van a las 07:00 y los de p. m. a las 16:00.
- **Roles:**
  - administrador, ingeniero (lee todo; captura solo en sus ámbitos) y capturista (**sin ninguna lectura**; captura solo en sus ámbitos);
  - al inicio, los tableristas capturan todas las fuentes;
  - capturista e ingeniero corrigen y llenan solo datos de las últimas 48 horas; más atrás, solo el administrador;
  - los permisos se verifican en el servidor en cada vista;
  - una cuenta por persona, nunca compartida; las personas se desactivan, no se borran.
- **Límites** con vigencia: cada muestra se evalúa con el límite vigente en su fecha.
- **Base de datos en producción:** SQLite dentro del contenedor de Cloud Run, replicada por Litestream.
  - Por eso el servicio corre con **una sola instancia** (`--max-instances 1`) y **CPU siempre asignada**.
  - Los comandos de `manage.py` contra producción se ejecutan **al arrancar** el contenedor, nunca en un job aparte.
  - Desplegar cuando nadie esté usando la app.
- **Si se sirve detrás de Firebase Hosting** (`refinia-ptar.web.app`): Firebase solo deja pasar la cookie `__session`, así que se usa `SESSION_COOKIE_NAME = "__session"` y `CSRF_USE_SESSIONS = True`, y se responde con `Cache-Control: private`. Además, Firebase corta las peticiones de más de 60 segundos.

## Datos de referencia
- Los Excel con datos reales están **fuera del repositorio**, en `C:\Users\srada\Desktop\referencia_ptar\`:
  - `tabla_referencia_1.xlsx`: aliado químico (Ecolab, antes Nalco), hoja «Entrada de Datos»;
  - `tabla_referencia_2.xlsx`: "SEGUIMIENTO UT DESCONTAMINACIÓN NUEVO", hojas «Datos LABORATORIO» a «ECODIESEL»;
  - `tabla_slop.xlsx`: "Tabla SLOP 2025", hojas «Entrada Datos» (pegada desde ROMSS) y «Jefatura Turno».
- **No van al repositorio**; `.gitignore` los excluye por si alguien los copia.
- Para leerlos con Python, abrirlos con `openpyxl` en `read_only=True`: el modo normal falla por las cachés de tablas dinámicas.
- «Hoja4» y «Rangos ICAV» de la tabla 2 son un ejemplo antiguo que ya no funciona: sus reglas y valores no se toman como referencia.
- En la importación, Claude revisa los valores que no se mapean automáticamente y **consulta al usuario cuando no pueda decidir**.

## Forma de trabajo
- Se desarrolla por fases (§14 de REQUISITOS.md). No adelantar fases sin que se pida.
- Si una decisión cambia, actualizar primero `docs/REQUISITOS.md`.
- Cada regla de validación, de permisos y de estadística lleva pruebas. La importación se prueba con los casos reales de §16 de REQUISITOS.md: "<10" (calificador), "7,,4" y "SB" (NaN), pH 73 (dudoso), horas a :59 y duplicados.

## Comandos
- Instalar dependencias: `uv sync`
- Servidor local (SQLite, `config.settings.dev`): `uv run python manage.py runserver 8010` (el 8000 lo usa Avante)
- Importar el histórico (idempotente; `--dry-run` simula): `uv run python manage.py import_history --user <admin> C:/Users/srada/Desktop/referencia_ptar/tabla_referencia_1.xlsx C:/Users/srada/Desktop/referencia_ptar/tabla_referencia_2.xlsx` (unos 2 minutos). El SLOP: `... import_history --user <admin> C:/Users/srada/Desktop/referencia_ptar/tabla_slop.xlsx` (segundos). El informe queda en Administración → Lotes de importación.
- Pruebas: `uv run python -m pytest`
- Preparar ya el archivo semanal (local): `uv run python manage.py weekly_export`
- Revisión de producción: `DJANGO_SETTINGS_MODULE=config.settings.prod uv run python manage.py check --deploy` (requiere `SECRET_KEY` y `ALLOWED_HOSTS`)
- Migraciones: `uv run python manage.py makemigrations` / `uv run python manage.py migrate`
- Crear administrador (local): `uv run python manage.py createsuperuser`
- Google Cloud (Git Bash, desde la raíz del repo), como en Avante:
  - una vez: `bash scripts/gcp/setup.sh`;
  - en cada despliegue: `bash scripts/gcp/deploy.sh`;
  - primer administrador: `bash scripts/gcp/create-admin.sh`;
  - reemplazar la base de producción por la local: `bash scripts/gcp/replace-db.sh db.sqlite3`;
  - respaldo en el OneDrive de Ecopetrol (también lo corre `deploy.sh`; el ejecutable `Descargar respaldos.cmd` de la carpeta `respaldos\` lo corre a voluntad): `bash scripts/gcp/backup.sh`;
  - guía en `docs/DESPLIEGUE.md`.

## Estructura
- `config/settings/`: `base`, `dev`, `test` y `prod`. La sesión usa la cookie `__session` y el token CSRF vive en la sesión (Firebase Hosting).
- `apps/accounts`: `User` (modelo de usuario, con `role` y `capture_forms`), `permissions.py` (`reader_required`, `admin_required`, `capture_required`), bloqueo por intentos fallidos (`lockout.py`), cambio de contraseña obligatorio (middleware) y `create_initial_admin`.
- `apps/catalog`: `Source`, `ProcessArea`, `SamplingPoint` y `PointAlias`, `Parameter` (rango físico), `Variable` (punto + parámetro + fuente, rango habitual), `Limit` (con vigencia; `Limit.objects.in_force(fecha)`), `CaptureForm` y `CaptureFormVariable` (con una sección opcional: el formato «BIOTA» tiene «Fase I», «DIAPAC», «Ecodiesel», «Aguas agrias a los separadores» y «Sodas gastadas»). Todo se gestiona en el admin.
- `apps/core`: `AuditEntry` y `audit.py` (`AuditedAdmin`: registra antes → después de cada cambio hecho en el admin, también en los inlines), `PrivateCacheMiddleware` (`Cache-Control: private`), `HtmxRedirectMiddleware` y la redirección de inicio por rol.
- `apps/capture`: página **Captura** (§6).
  - `grid.py`: las celdas de cada variable según su frecuencia (`slots_of`), quién puede cambiar un valor (`may_change`: el capturista, solo lo suyo de las últimas 48 horas; el ingeniero, lo de sus formatos de las últimas 48 horas) o llenar una celda vacía (`may_add`: los dos, solo muestras de las últimas 48 horas); solo el administrador no tiene límite de tiempo y la rejilla de un formato para un día (`build`: las secciones una debajo de otra y, dentro de cada una, las variables de un punto juntas).
  - `views.py`: la rejilla, guardar una celda (`save_cell`, responde JSON: guardado, inválido, pide confirmar, conflicto…) y su historial. `static/js/capture.js` maneja el teclado, las confirmaciones con motivo y la barra de la celda.
- `apps/dashboards`: **Variables importantes**, **Explorador** e **ICAV** (§7).
  - `ImportantVariable` e `ImportantVariableItem`: una tarjeta con su título y su lista de variables (misma unidad, hasta 8 puntos, `MAX_POINTS`), en el admin.
  - `stats.py`: muestras (sin dudosos), ventanas por días calendario, estadística descriptiva, límites con vigencia (`LimitBook`) y agregación.
  - `charts.py`: los datos de cada gráfica (color = punto, forma = fuente, límites, horas de Bogotá) y `Figure` (una gráfica de la página: sus datos, su id y el título y el nombre de lo que bajan sus botones; `figure()` la arma para un rango de días). `static/js/charts.js` las dibuja y, con los botones de cada gráfica, descarga la imagen como PNG con título y leyenda o la copia al portapapeles («Copiar imagen», solo si el navegador lo permite).
  - Los tres botones de todas las gráficas están en `templates/dashboards/_chart_buttons.html`. «Exportar a Excel» es la misma página con `?excel=<id de la gráfica>` (etiqueta `excel_url`): cada vista le pasa sus `Figure` a `views.chart_excel`, que responde con el Excel de esa gráfica sola; `export.py` lo escribe desde los datos que dibuja la gráfica, igual para todas.
  - `panels.py` (tarjetas de variables importantes) y `explorer.py` (formulario y series).
  - `slop.py`: el informe diario de SLOP (§7.4). Las 24 variables de ROMSS, las filas y las fórmulas de la hoja (producción neta y cuadre) por código de punto y de parámetro; un día con una celda vacía queda incompleto; las gráficas (`static/js/charts.js`, también las barras de `BarChart`) y el Excel del informe («Exportar informe a Excel»).
  - `WeeklyChart` y `WeeklyChartVariable`: las gráficas del ICAV, una lista de variables con la misma unidad (hasta 8 puntos), en el admin. `weekly.py`: la semana de miércoles a martes (`week_start`) y los promedios diarios. Sus gráficas llevan `fullDates` (fechas «18/11/2026») y `valueLabels` (el valor a la derecha de cada punto; `charts.js` separa los de un día que se tocarían, sin cambiar su orden).
- `apps/measurements`: `Measurement` (formato largo; `time_precision`: hora exacta, a. m., p. m. o solo el día; `taken_at` es el inicio del periodo cuando no hay hora), `MeasurementHistory` (nunca se borra), `values.py` (qué es un valor: `parse_value`, rangos) y `records.py` (crear, corregir y borrar con historial; `version` detecta cambios de otra persona). En el admin, solo lectura: se corrige desde la captura.
- `apps/imports`: `ImportBatch` (con conteos e informe), `maps.py` (lee `import_maps/`), `catalog.py` (crea el catálogo inicial que falte), `workbook.py` (busca las tablas de Excel en el XML del libro y lee valores y fórmulas), `timeline.py` (redondeo y deducción de horas por la secuencia), `importer.py` y el comando `import_history`.
- `apps/exports`: página **Exportaciones** (§10), del administrador y los ingenieros (`reader_required`): la exportación por laboratorio y fechas (`views.download`) y, solo para el administrador (`admin_required`), el archivo semanal del domingo anterior (`WeeklyExport`, `weekly.py`), que `WeeklyExportMiddleware` dispara en segundo plano con la primera visita después del lunes. `workbook.py` escribe los Excel; `storage.py` los guarda en el bucket (`EXPORTS_BUCKET`) o en `exports/` en local.
- `import_maps/`: `catalog/*.csv` (fuentes, zonas, puntos con alias, parámetros con rango físico) y un mapeo por tabla de Excel (`Tabla1.csv`, `Laboratorio.csv`…), una fila por columna, buscada por su encabezado. Cuando dos libros usan el mismo nombre de tabla, el mapeo lleva también la hoja y se usa primero: `Tabla1@Entrada Datos.csv` es el de la tabla SLOP. Solo encabezados y códigos, nunca valores.
- `templates/`: `base.html` lleva la barra de RefinIA y el menú según el rol. `static/css/app.css` lleva los tokens y la barra copiados de `refinia-portal`.
- `docker/` (`start.sh`, `litestream.yml`, `fetch_seed.py`), `Dockerfile`, `scripts/gcp/` y `docs/DESPLIEGUE.md`: despliegue en Cloud Run. La carpeta de la réplica en el bucket es `LITESTREAM_PATH` (por defecto `db`); `replace-db.sh` empieza una nueva.
