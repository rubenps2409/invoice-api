// Totals per month as columns, in SVG. One currency, one series, so there is no legend: the title
// says what it is. The exact figures are also in the table under it, so nothing depends on
// seeing the chart or on hovering it.

import { h, s, clear } from "./dom.js";
import { text } from "./strings.js";
import { money, monthLabel, tick } from "./format.js";

const HEIGHT = 200;
const MARGIN = { top: 22, right: 4, bottom: 24, left: 52 };
const MAX_COLUMN = 24;
const RADIUS = 4;
const MAX_MONTHS = 24; // older ones are in the table

function nextMonth(yearMonth) {
  const [year, month] = yearMonth.split("-").map(Number);
  return month === 12 ? `${year + 1}-01` : `${year}-${String(month + 1).padStart(2, "0")}`;
}

// A month without invoices is a gap in time, not a missing category: it gets an empty place.
function fillMonths(rows) {
  if (rows.length === 0) return [];
  const known = new Map(rows.map((row) => [row.month, row]));
  const last = rows[rows.length - 1].month;
  const all = [];
  for (let month = rows[0].month, i = 0; month <= last && i < 1200; month = nextMonth(month), i += 1) {
    all.push(known.get(month) ?? { month, count: 0, total_amount: "0" });
  }
  return all.slice(-MAX_MONTHS);
}

// Three or four round numbers that cover the values, always with zero.
function ticks(low, high) {
  const span = high - low || 1;
  const power = 10 ** Math.floor(Math.log10(span / 3));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => span / n <= 4);
  const out = [];
  for (let n = Math.floor(low / step); n * step < high + step; n += 1) out.push(n * step);
  return out;
}

// Rounded at the end of the data, square on the zero line.
function columnPath(x, width, zero, end) {
  const up = end < zero;
  const r = Math.min(RADIUS, width / 2, Math.abs(zero - end));
  const shoulder = up ? end + r : end - r;
  const sweep = up ? 1 : 0;
  return `M${x},${zero}V${shoulder}A${r},${r} 0 0 ${sweep} ${x + r},${end}H${x + width - r}A${r},${r} 0 0 ${sweep} ${x + width},${shoulder}V${zero}Z`;
}

export function monthChart(byMonth, currency) {
  const rows = fillMonths(byMonth).map((row) => ({ ...row, value: Number(row.total_amount) }));
  const describe = (row) => `${monthLabel(row.month)}: ${money(row.total_amount, currency)}, ${text.summary.invoices(row.count)}`;
  const peak = rows.reduce((best, row, i) => (Math.abs(row.value) > Math.abs(rows[best].value) ? i : best), 0);
  const plot = h("div", { class: "chart-plot" });
  const tip = h("div", { class: "chart-tip", role: "status", hidden: true });
  const box = h("div", {
    class: "chart",
    tabIndex: 0,
    role: "group",
    "aria-label": text.summary.chartLabel(currency, describe(rows[peak])),
  }, plot, tip);
  let columns = [];
  let active = -1;

  function activate(index) {
    columns[active]?.mark?.classList.remove("on");
    active = index;
    tip.hidden = index < 0;
    if (index < 0) return;
    const { mark, center, top } = columns[index];
    const row = rows[index];
    mark?.classList.add("on");
    clear(tip).append(
      h("strong", null, money(row.total_amount, currency)),
      h("span", null, `${monthLabel(row.month)} · ${text.summary.invoices(row.count)}`),
    );
    // Above the column, or beside it when it is too tall to leave room.
    const half = tip.offsetWidth / 2;
    const above = top - tip.offsetHeight - 6;
    const aside = above < 0 ? half + MAX_COLUMN / 2 + 8 : 0;
    const x = center > plot.clientWidth / 2 ? center - aside : center + aside;
    tip.style.left = `${Math.max(half, Math.min(plot.clientWidth - half, x))}px`;
    tip.style.top = `${Math.max(0, above)}px`;
  }

  function draw() {
    const width = plot.clientWidth;
    if (width === 0) return;
    const inner = { width: width - MARGIN.left - MARGIN.right, height: HEIGHT - MARGIN.top - MARGIN.bottom };
    const values = rows.map((row) => row.value);
    const marks = ticks(Math.min(0, ...values), Math.max(0, ...values));
    const [low, high] = [marks[0], marks[marks.length - 1]];
    const y = (value) => MARGIN.top + inner.height * (1 - (value - low) / (high - low));
    const band = inner.width / rows.length;
    const thick = Math.min(MAX_COLUMN, Math.max(2, band - 2));
    const every = Math.ceil(64 / band); // one label for each 64 px at most
    const svg = s("svg", { width, height: HEIGHT, viewBox: `0 0 ${width} ${HEIGHT}`, "aria-hidden": "true" });

    for (const value of marks) {
      svg.append(
        s("line", { class: value === 0 ? "axis" : "gridline", x1: MARGIN.left, x2: width - MARGIN.right, y1: y(value), y2: y(value) }),
        s("text", { class: "tick", x: MARGIN.left - 8, y: y(value) + 4, "text-anchor": "end" }, tick(value, high)),
      );
    }
    columns = rows.map((row, i) => {
      const center = MARGIN.left + band * (i + 0.5);
      const end = y(row.value);
      const mark = row.value === 0 ? null : s("path", { class: "column", d: columnPath(center - thick / 2, thick, y(0), end) });
      if (mark) svg.append(mark);
      if ((rows.length - 1 - i) % every === 0) {
        svg.append(s("text", { class: "tick", x: Math.min(center, width - 22), y: HEIGHT - 6, "text-anchor": "middle" }, monthLabel(row.month, { short: true })));
      }
      const target = s("rect", { class: "hit", x: MARGIN.left + band * i, y: 0, width: band, height: HEIGHT });
      target.addEventListener("pointerenter", () => activate(i));
      svg.append(target);
      return { mark, center, top: Math.min(end, y(0)) };
    });
    clear(plot).append(svg);
    activate(-1);
  }

  plot.addEventListener("pointerleave", () => activate(-1));
  box.addEventListener("blur", () => activate(-1));
  box.addEventListener("keydown", (event) => {
    const moves = { ArrowRight: active + 1, ArrowLeft: active < 0 ? rows.length - 1 : active - 1, Home: 0, End: rows.length - 1 };
    if (!Object.hasOwn(moves, event.key)) return;
    event.preventDefault();
    activate(Math.max(0, Math.min(rows.length - 1, moves[event.key])));
  });
  // Removing the chart from the page is the last change of size it reports.
  const observer = new ResizeObserver(() => (plot.isConnected ? draw() : observer.disconnect()));
  observer.observe(plot);
  return box;
}

export function monthTable(byMonth, currency) {
  return h(
    "details",
    { class: "chart-table" },
    h("summary", null, text.summary.asTable),
    h(
      "table",
      { class: "grid" },
      h("caption", { class: "sr-only" }, `${text.summary.byMonth} (${currency})`),
      h(
        "thead",
        null,
        h("tr", null, h("th", { scope: "col" }, text.summary.month), h("th", { scope: "col", class: "num" }, text.fields.total), h("th", { scope: "col", class: "num" }, text.shell.tabs.invoices)),
      ),
      h(
        "tbody",
        null,
        byMonth.map((row) =>
          h("tr", null, h("td", null, monthLabel(row.month)), h("td", { class: "num" }, money(row.total_amount, currency)), h("td", { class: "num" }, String(row.count))),
        ),
      ),
    ),
  );
}
