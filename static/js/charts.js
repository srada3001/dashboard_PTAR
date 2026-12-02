/* Draws the charts of the reading views with ECharts (docs/REQUISITOS.md §7).

   Everything is decided on the server (apps/dashboards/charts.py); this only draws it:
   - color = the point, marker shape = the source; a hollow marker is a value with "<" or ">";
   - a value that does not exist leaves a gap: the line breaks where a series goes longer than
     usual without data (three times its usual step, and at least a day), or where a day, week
     or month of means is missing;
   - with several parameters (the explorer), each one has its own line dash;
   - dashed lines are the limits, each in its point's color, only while they are in force;
   - the buttons above hide and show parameters, points and sources;
   - charts of the same data-group zoom together;
   - the ICAV charts, like the report's, label each day with its full date ("18/11/2026") and
     write every value beside its marker, spread apart where values of a day would touch;
   - under data-image, one button downloads what is visible as a PNG, with a title and a legend,
     and the one beside it copies that same image to the clipboard.
   Times arrive as Bogotá's wall clock in UTC seconds and the chart draws in UTC, so it shows
   Bogotá's hours whatever the browser's time zone. */

(function () {
  "use strict";

  const INK = { text: "#17202a", soft: "#5a6874", faint: "#8b97a3", grid: "#e7ebf0", axis: "#c3cad3" };
  const FONT = '"IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif';
  const DAY = 86400;
  const MANY = 3000; // past this, a series is drawn without markers
  const VALUE_SIZE = 11; // px, the values written over the markers
  const VALUE_GAP = 4; // px between a marker and its value
  const WEEKDAYS = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
  const PERIOD_NOTES = { day: "Promedios diarios", week: "Promedios semanales", month: "Promedios mensuales" };
  const MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
    "septiembre", "octubre", "noviembre", "diciembre"];
  // An image can go to the clipboard only from a secure page (https or localhost) of a recent browser.
  const CAN_COPY = Boolean(window.isSecureContext && window.ClipboardItem && navigator.clipboard && navigator.clipboard.write);

  const pad = (n) => String(n).padStart(2, "0");

  function number(value, decimals) {
    return value.toFixed(decimals).replace(".", ",");
  }

  function axisNumber(value) {
    return String(Number(value.toPrecision(8))).replace(".", ",");
  }

  function escape(text) {
    return String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  }

  function dayText(t) {
    const d = new Date(t * 1000);
    return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
  }

  /** "18/11/2026", as the ICAV report writes its dates. */
  function fullDate(t) {
    const d = new Date(t * 1000);
    return `${pad(d.getUTCDate())}/${pad(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`;
  }

  /** When a sample was taken, with the precision it is known: hour, a. m./p. m. or the day. */
  function whenText(t, precision) {
    const d = new Date(t * 1000);
    switch (precision) {
      case "h": return `${dayText(t)} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
      case "a": return `${dayText(t)} a. m.`;
      case "p": return `${dayText(t)} p. m.`;
      default: return dayText(t);
    }
  }

  function periodText(t, period, date = dayText) {
    const d = new Date(t * 1000);
    if (period === "week") return `Semana del ${date(t)}`;
    if (period === "month") return `${MONTHS[d.getUTCMonth()]} de ${d.getUTCFullYear()}`;
    return date(t);
  }

  /** The longest step between two samples that still draws a line. */
  function gapLimit(rows, fixed) {
    if (fixed) return fixed;
    if (rows.length < 2) return Infinity;
    const steps = [];
    for (let i = 1; i < rows.length; i++) steps.push(rows[i][0] - rows[i - 1][0]);
    steps.sort((a, b) => a - b);
    return Math.max(3 * steps[Math.floor(steps.length / 2)], DAY);
  }

  // ------------------------------------------------------------ values written over the markers

  /** The value beside a marker, with its parameter's decimals, as in the report: on its right, in
      dark ink with a white halo so that it reads over a line. */
  function valueLabel() {
    return {
      show: true,
      position: "right",
      distance: VALUE_GAP,
      offset: [0, 0], // back where ECharts puts it on every redraw; valueShift moves it
      color: INK.text,
      fontFamily: FONT,
      fontSize: VALUE_SIZE,
      textBorderColor: "#ffffff",
      textBorderWidth: 3,
      formatter: (params) => (params.value[1] === null ? "" : number(params.value[1], params.data.decimals)),
    };
  }

  /** The top and bottom (px) between which values may go: the plot, and one line over it. */
  function valueBounds(chart, height) {
    try {
      const rect = chart.getModel().getComponent("grid").coordinateSystem.getRect();
      return [Math.max(0, rect.y - height), rect.y + rect.height];
    } catch (error) {
      return [0, chart.getHeight()];
    }
  }

  /** How far down each value goes from where ECharts writes it, centered beside its marker
      ({"series:item" → dy, px}). Each value sits just over the line through its marker. Within a
      day, values that would touch are spread apart as little as possible, in the order of their
      markers (top to bottom) and inside the plot. */
  function placeValues(chart, series, height) {
    const days = new Map(); // {time: [{key, y}]}
    series.forEach(({ items }, s) => {
      items.forEach((item, i) => {
        const [time, value] = item.value;
        if (value === null) return;
        const y = chart.convertToPixel({ gridIndex: 0 }, [time, value])[1];
        if (!days.has(time)) days.set(time, []);
        days.get(time).push({ key: `${s}:${i}`, y });
      });
    });
    const [ceiling, floor] = valueBounds(chart, height);
    const line = height + 1; // a value and the space under it
    const shifts = new Map();
    for (const values of days.values()) {
      values.sort((a, b) => a.y - b.y);
      // The tops wanted, less the spacing (n lines for the n-th value), must not decrease: the
      // closest such tops are the means of runs of them (pool adjacent violators), kept inside
      // the plot.
      const runs = [];
      values.forEach((value, n) => {
        runs.push({ sum: value.y - height + 3 - n * line, count: 1 });
        while (runs.length > 1 && runs.at(-2).sum / runs.at(-2).count > runs.at(-1).sum / runs.at(-1).count) {
          const last = runs.pop();
          runs.at(-1).sum += last.sum;
          runs.at(-1).count += last.count;
        }
      });
      const lowest = Math.max(floor - height - (values.length - 1) * line, ceiling);
      let n = 0;
      for (const run of runs) {
        const top = Math.min(Math.max(run.sum / run.count, ceiling), lowest);
        for (let k = 0; k < run.count; k++, n++) {
          shifts.set(values[n].key, top + n * line - (values[n].y - height / 2));
        }
      }
    }
    return shifts;
  }

  /** How far down to move a value (dy, px). ECharts asks value by value, after laying the chart
      out; all of them are placed on the first ask, and again after a resize. */
  function valueShift(chart, written, params) {
    const size = `${chart.getWidth()}x${chart.getHeight()}`;
    if (written.size !== size) {
      written.size = size;
      written.shifts = placeValues(chart, written.series, params.labelRect.height);
    }
    const dy = written.shifts.get(`${params.seriesIndex}:${params.dataIndex}`);
    return dy ? { dy } : {};
  }

  // ------------------------------------------------------------ images: download and copy

  /** A chart drawn offscreen at the size of the images, as a PNG (data URL); `build(chart)` gives
      its option. */
  function picture(build) {
    const box = document.createElement("div");
    box.style.cssText = "position: fixed; left: -10000px; top: 0; width: 1100px; height: 620px;";
    document.body.appendChild(box);
    const chart = echarts.init(box, null, { locale: "ES", renderer: "canvas" });
    try {
      chart.setOption(build(chart));
      return chart.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#ffffff" });
    } finally {
      chart.dispose();
      box.remove();
    }
  }

  function save(url, name) {
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
  }

  function pngBlob(url) {
    const bytes = atob(url.slice(url.indexOf(",") + 1));
    const array = new Uint8Array(bytes.length);
    for (let i = 0; i < bytes.length; i++) array[i] = bytes.charCodeAt(i);
    return new Blob([array], { type: "image/png" });
  }

  let status = null; // says to screen readers whether the image was copied
  const restoring = new WeakMap();

  /** The button says for a moment how the copy went. */
  function tell(button, text) {
    if (status) status.textContent = text;
    if (!button.dataset.label) button.dataset.label = button.textContent;
    button.textContent = text;
    clearTimeout(restoring.get(button));
    restoring.set(button, setTimeout(() => { button.textContent = button.dataset.label; }, 2500));
  }

  /** Puts the image on the clipboard, to paste it straight in the report. */
  function copy(button, url) {
    let copied;
    try {
      copied = navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob(url) })]);
    } catch (error) {
      copied = Promise.reject(error);
    }
    copied.then(() => tell(button, "Imagen copiada"), () => tell(button, "No se pudo copiar"));
  }

  /** The two buttons of a chart: download and copy the PNG that `image(title)` draws. The copy
      button is shown only where the browser can copy images. */
  function imageButtons(figure, image) {
    const tools = figure.querySelector("[data-image]");
    if (!tools) return;
    const { image: name, imageTitle: title } = tools.dataset;
    tools.querySelector("[data-download]").addEventListener("click", () => save(image(title), name));
    const button = tools.querySelector("[data-copy]");
    if (button && CAN_COPY) {
      button.hidden = false;
      button.addEventListener("click", () => copy(button, image(title)));
    }
  }

  // ------------------------------------------------------------ charts

  class Chart {
    constructor(figure) {
      this.figure = figure;
      this.data = JSON.parse(document.getElementById(figure.dataset.chart).textContent);
      this.hiddenParameters = new Set();
      this.hiddenPoints = new Set();
      this.hiddenSources = new Set();
      this.drawn = []; // the series on the chart, in ECharts' order (limits come after them)
      this.canvas = figure.querySelector("[data-canvas]");
      this.chart = echarts.init(this.canvas, null, { locale: "ES", renderer: "canvas" });
      if (figure.dataset.group) {
        this.chart.group = figure.dataset.group;
        echarts.connect(figure.dataset.group);
      }
      new ResizeObserver(() => this.chart.resize()).observe(this.canvas);
      this.listen();
      imageButtons(figure, (title) => this.image(title));
      this.draw();
    }

    listen() {
      this.figure.querySelectorAll("[data-parameter]").forEach((button) => {
        button.addEventListener("click", () => this.toggle(button, this.hiddenParameters, Number(button.dataset.parameter)));
      });
      this.figure.querySelectorAll("[data-point]").forEach((button) => {
        button.addEventListener("click", () => this.toggle(button, this.hiddenPoints, Number(button.dataset.point)));
      });
      this.figure.querySelectorAll("[data-source]").forEach((button) => {
        button.addEventListener("click", () => this.toggle(button, this.hiddenSources, Number(button.dataset.source)));
      });
    }

    toggle(button, hidden, index) {
      if (hidden.has(index)) hidden.delete(index);
      else hidden.add(index);
      button.setAttribute("aria-pressed", String(!hidden.has(index)));
      this.draw();
    }

    visible(series) {
      return !this.hiddenParameters.has(series.parameter) && !this.hiddenPoints.has(series.point) && !this.hiddenSources.has(series.source);
    }

    /** ECharts data items of a series, with null items where the line must break. */
    items(series, color) {
      const { period, gap } = this.data;
      const limit = gapLimit(series.data, gap);
      const items = [];
      let previous = null;
      for (const row of series.data) {
        const [t, value] = row;
        if (previous !== null && t - previous > limit) items.push({ value: [(previous + t) * 500, null] });
        const qualified = period ? row[3] > 0 : row[2] !== "";
        const item = { value: [t * 1000, value], row, decimals: series.decimals };
        if (qualified) {
          item.itemStyle = { color: "#ffffff", borderColor: color, borderWidth: 1.5 };
          item.symbolSize = 9;
        }
        items.push(item);
        previous = t;
      }
      return items;
    }

    tooltip(params) {
      const { unit, period } = this.data;
      const { decimals } = this.drawn[params.seriesIndex];
      const row = params.data.row;
      const name = `<span style="color:${params.color}">●</span> ${escape(params.seriesName)}`;
      const units = unit ? ` ${escape(unit)}` : "";
      if (period) {
        const [t, mean, n, qualified] = row;
        const [one, many] = this.data.countLabel || ["muestra", "muestras"]; // the SLOP counts days
        const detail = `${n} ${n === 1 ? one : many}${qualified ? `, ${qualified} con «&lt;» o «&gt;»` : ""}`;
        const when = periodText(t, period, this.data.fullDates ? fullDate : dayText);
        return `${name}<br>${when}: <b>${number(mean, decimals)}</b>${units}<br><span style="color:${INK.soft}">${detail}</span>`;
      }
      const [t, value, qualifier, precision] = row;
      return `${name}<br>${whenText(t, precision)}: <b>${escape(qualifier)}${number(value, decimals)}</b>${units}`;
    }

    /** A day on an axis that has one label per day: "18/11/2026" (the ICAV) or "lun 19". */
    dayLabel(t) {
      if (this.data.fullDates) return fullDate(t);
      const d = new Date(t * 1000);
      return `${WEEKDAYS[d.getUTCDay()]} ${d.getUTCDate()}`;
    }

    draw() {
      this.chart.setOption(this.option(), { replaceMerge: ["series", "dataZoom"] });
    }

    /** The visible series as a PNG, with a title and a legend, to paste in a report. */
    image(title) {
      return picture((chart) => {
        const option = this.option(chart);
        const names = this.drawn.map((s) => s.name);
        const limits = [...new Set(this.data.limits.filter((l) => !this.hiddenPoints.has(l.point)).map((l) => l.text))];
        const rows = Math.ceil(names.length / 4);
        let text = title;
        // A zoomed chart (the explorer) is saved as it is seen, and its title says so.
        const [zoomed] = this.chart.getOption().dataZoom || [];
        if (zoomed && zoomed.startValue != null && (zoomed.start > 0 || zoomed.end < 100)) {
          option.xAxis.min = zoomed.startValue;
          option.xAxis.max = zoomed.endValue;
          text += ` (acercamiento: del ${dayText(zoomed.startValue / 1000)} al ${dayText(zoomed.endValue / 1000 - 1)})`; // the axis ends at 00:00 of the next day
        }
        option.title = {
          text,
          subtext: [...limits, PERIOD_NOTES[this.data.period] || ""].filter(Boolean).join(" · "),
          left: 16,
          top: 10,
          textStyle: { fontFamily: FONT, fontSize: 16, fontWeight: 600, color: INK.text },
          subtextStyle: { fontFamily: FONT, fontSize: 12, color: INK.soft },
        };
        option.legend = {
          data: names, left: 16, right: 16, bottom: 10, itemWidth: 24, itemGap: 16,
          textStyle: { fontFamily: FONT, fontSize: 12, color: INK.text },
        };
        option.grid = { ...option.grid, left: 16, right: this.data.valueLabels ? 48 : 24, top: 100, bottom: 24 + rows * 24 };
        option.dataZoom = [];
        return option;
      });
    }

    /** The ECharts option of the visible series, for `chart` (this one, or the image's). */
    option(chart = this.chart) {
      const { parameters, points, sources, limits, start, end, unit, valueLabels } = this.data;
      const series = [];
      // The values written over the markers (the ICAV charts): where each one goes is worked out
      // for the whole chart at once, when ECharts lays it out (valueShift).
      const written = valueLabels ? { series: [], size: null, shifts: null } : null;
      this.drawn = this.data.series.filter((s) => this.visible(s));
      for (const s of this.drawn) {
        const color = points[s.point].color;
        const dash = parameters[s.parameter].dash;
        const items = this.items(s, color);
        const many = items.length > MANY;
        const symbolSize = items.length > 400 ? 5 : 7;
        if (written) written.series.push({ items });
        series.push({
          type: "line",
          name: s.name,
          data: items,
          symbol: sources[s.source].symbol,
          symbolSize,
          showSymbol: !many,
          sampling: many ? "lttb" : undefined,
          connectNulls: false,
          color,
          lineStyle: { width: 1.5, color, opacity: 0.85, type: dash.length ? dash : "solid" },
          emphasis: { focus: "series", lineStyle: { width: 2 } },
          label: written ? valueLabel() : undefined,
          labelLayout: written ? (params) => valueShift(chart, written, params) : undefined,
          animation: false,
          z: 2,
        });
      }
      for (const limit of limits) {
        if (this.hiddenPoints.has(limit.point) || this.hiddenParameters.has(limit.parameter)) continue;
        for (const value of limit.values) {
          series.push({
            type: "line",
            name: limit.text,
            data: [[limit.from * 1000, value], [limit.to * 1000, value]],
            symbol: "none",
            silent: true,
            tooltip: { show: false },
            lineStyle: { type: [6, 4], width: 1.5, color: limit.color },
            animation: false,
            z: 1,
          });
        }
      }

      const zoom = "zoom" in this.figure.dataset;
      return {
        useUTC: true,
        animation: false,
        textStyle: { fontFamily: FONT, color: INK.text },
        // Room on the right for the values of the last day and for its date.
        grid: { left: 8, right: valueLabels ? 48 : 16, top: 28, bottom: zoom ? 56 : 8, containLabel: true },
        tooltip: {
          trigger: "item",
          confine: true,
          formatter: (params) => this.tooltip(params),
          backgroundColor: "#ffffff",
          borderColor: INK.axis,
          textStyle: { color: INK.text, fontFamily: FONT, fontSize: 13 },
        },
        xAxis: {
          type: "time",
          min: start * 1000,
          max: end * 1000,
          axisLine: { lineStyle: { color: INK.axis } },
          axisTick: { lineStyle: { color: INK.axis } },
          // A week or a month of days (the ICAV and the SLOP): one label per day.
          minInterval: this.data.days ? DAY * 1000 : undefined,
          axisLabel: {
            color: INK.soft,
            hideOverlap: true,
            formatter: this.data.days ? (v) => this.dayLabel(v / 1000) : undefined,
          },
          splitLine: { show: false },
          // Only a guide line: if it also triggered the (per item) tooltip, ECharts would call the
          // formatter without an item after each redraw, and the redraw would stop there.
          axisPointer: { show: true, type: "line", triggerTooltip: false, lineStyle: { color: INK.faint }, label: { show: false } },
        },
        yAxis: {
          type: "value",
          scale: true,
          name: unit,
          nameTextStyle: { color: INK.soft, align: "left" },
          axisLine: { show: false },
          axisLabel: { color: INK.soft, formatter: axisNumber },
          splitLine: { lineStyle: { color: INK.grid } },
        },
        dataZoom: zoom ? [{ type: "slider", height: 20, bottom: 8, labelFormatter: (v) => dayText(v / 1000), borderColor: INK.axis }] : [],
        series,
      };
    }
  }

  /** Bars of one day (the SLOP recovered by origin, apps/dashboards/slop.py): a category each, its
      value and its share of the total; a category without a value has no bar. */
  class BarChart {
    constructor(figure) {
      this.data = JSON.parse(document.getElementById(figure.dataset.chart).textContent);
      this.canvas = figure.querySelector("[data-canvas]");
      this.chart = echarts.init(this.canvas, null, { locale: "ES", renderer: "canvas" });
      new ResizeObserver(() => this.chart.resize()).observe(this.canvas);
      imageButtons(figure, (title) => this.image(title));
      this.chart.setOption(this.option());
    }

    label(index) {
      const { values, shares, decimals, unit } = this.data;
      const value = values[index];
      if (value === null) return "sin datos";
      const share = shares[index] === null ? "" : ` (${number(shares[index], 0)} %)`;
      return `${number(value, decimals)} ${unit}${share}`;
    }

    option() {
      const { categories, values, color, unit } = this.data;
      return {
        animation: false,
        textStyle: { fontFamily: FONT, color: INK.text },
        grid: { left: 8, right: 16, top: 28, bottom: 8, containLabel: true },
        tooltip: {
          trigger: "item",
          confine: true,
          formatter: (params) => `${escape(categories[params.dataIndex])}: <b>${this.label(params.dataIndex)}</b>`,
          backgroundColor: "#ffffff",
          borderColor: INK.axis,
          textStyle: { color: INK.text, fontFamily: FONT, fontSize: 13 },
        },
        xAxis: {
          type: "category",
          data: categories,
          axisLine: { lineStyle: { color: INK.axis } },
          axisTick: { show: false },
          axisLabel: { color: INK.soft, interval: 0 }, // every category, also on a narrow screen
        },
        yAxis: {
          type: "value",
          name: unit,
          nameTextStyle: { color: INK.soft, align: "left" },
          axisLine: { show: false },
          axisLabel: { color: INK.soft, formatter: axisNumber },
          splitLine: { lineStyle: { color: INK.grid } },
        },
        series: [{
          type: "bar",
          data: values,
          barMaxWidth: 56,
          itemStyle: { color, borderRadius: [3, 3, 0, 0] },
          // On the bar, only its value and share; the tooltip has the unit. A bar of 0 says just "0".
          label: {
            show: true, position: "top", color: INK.text,
            formatter: (params) => {
              const { values, shares, decimals } = this.data;
              const value = values[params.dataIndex];
              if (!value) return "0";
              const share = shares[params.dataIndex];
              return share === null ? number(value, decimals) : `${number(value, decimals)}\n${number(share, 0)} %`;
            },
          },
        }],
      };
    }

    /** The bars as a PNG, with a title. */
    image(title) {
      return picture(() => {
        const option = this.option();
        option.title = {
          text: title, left: 16, top: 10,
          textStyle: { fontFamily: FONT, fontSize: 16, fontWeight: 600, color: INK.text },
        };
        option.grid = { ...option.grid, left: 16, right: 24, top: 72, bottom: 24 };
        return option;
      });
    }
  }

  function start() {
    if (CAN_COPY) {
      status = document.createElement("p");
      status.className = "sr-only";
      status.setAttribute("role", "status");
      document.body.appendChild(status);
    }
    document.querySelectorAll("figure[data-chart]").forEach((figure) => {
      if ("bars" in figure.dataset) new BarChart(figure);
      else new Chart(figure);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
