import { h } from "./dom.js";
import { request } from "./api.js";
import { text } from "./strings.js";
import { money, percent } from "./format.js";
import { store } from "./store.js";
import { monthChart, monthTable } from "./chart.js";
import { fillWith } from "./ui.js";

// Bars are drawn with the share of the largest value, so what is plotted is only ever a ratio of
// the amounts the API sent; nothing is added up here.
function share(value, max) {
  const n = Number(value);
  const m = Number(max);
  if (!Number.isFinite(n) || !Number.isFinite(m) || m <= 0) return 0;
  return Math.max(0, Math.min(100, (Math.abs(n) / m) * 100));
}

function bars(rows, currency) {
  const max = rows.reduce((top, row) => Math.max(top, Math.abs(Number(row.amount))), 0);
  return h(
    "ul",
    { class: "bars" },
    rows.map((row) => {
      const fill = h("span", { class: "bar-fill", "aria-hidden": "true" });
      fill.style.width = `${share(row.amount, max)}%`;
      return h(
        "li",
        { class: "bar-row" },
        h("span", { class: "bar-label" }, row.label),
        h("span", { class: "bar-track" }, fill),
        h("span", { class: "bar-value mono" }, money(row.amount, currency)),
        h("span", { class: "bar-count muted" }, text.summary.invoices(row.count)),
      );
    }),
  );
}

// Nothing to show if no invoice of the currency has a breakdown.
function rateTable(rows, currency) {
  if (rows.every((row) => row.rate === null)) return [];
  const head = (label, props) => h("th", { scope: "col", ...props }, label);
  return [
    h("h3", null, text.summary.byRate),
    h(
      "div",
      { class: "rates" },
      h(
        "table",
        { class: "grid" },
        h(
          "thead",
          null,
          h("tr", null, head(text.fields.rate), head(text.fields.base, { class: "num" }), head(text.fields.tax, { class: "num" })),
        ),
        h(
          "tbody",
          null,
          rows.map((row) =>
            h(
              "tr",
              null,
              h("td", null, row.rate === null ? text.summary.noRate : percent(row.rate)),
              h("td", { class: "num mono" }, money(row.base_amount, currency)),
              h("td", { class: "num mono" }, money(row.tax_amount, currency)),
            ),
          ),
        ),
      ),
    ),
  ];
}

function currencyCard(summary) {
  const cur = summary.currency;
  const stat = (label, value, strong = false) =>
    h("div", { class: strong ? "stat strong" : "stat" }, h("dt", null, label), h("dd", { class: "mono" }, value));
  return h(
    "article",
    { class: "card summary-card", "aria-label": cur },
    h("header", { class: "summary-head" }, h("h2", null, cur), h("span", { class: "muted" }, text.summary.invoices(summary.count))),
    h(
      "dl",
      { class: "stats" },
      stat(text.fields.total, money(summary.total_amount, cur), true),
      stat(text.fields.base, money(summary.base_amount, cur)),
      stat(text.fields.tax, money(summary.tax_amount, cur)),
      stat(text.fields.withholding, money(summary.withholding_amount, cur)),
    ),
    h("h3", null, text.summary.byMonth),
    monthChart(summary.by_month, cur),
    monthTable(summary.by_month, cur),
    ...rateTable(summary.by_tax_rate, cur),
    h("h3", null, text.summary.byCategory),
    bars(
      summary.by_category.map((c) => ({
        label: store.categoryName(c.category_id) ?? text.summary.uncategorised,
        amount: c.total_amount,
        count: c.count,
      })),
      cur,
    ),
  );
}

export function summaryView() {
  // Read at the same time as the summary, which only carries the ids of the categories.
  const names = store.load().catch(() => {});
  const from = h("input", { id: "s-from", type: "date", onchange: () => refresh() });
  const to = h("input", { id: "s-to", type: "date", onchange: () => refresh() });
  const body = h("div", { class: "summary-body", "aria-live": "polite" });

  async function load() {
    const query = { date_from: from.value, date_to: to.value };
    const [{ currencies }] = await Promise.all([request("GET", "/invoices/summary", { query }), names]);
    if (currencies.length === 0) return h("p", { class: "muted" }, text.summary.empty);
    const cards = currencies.map(currencyCard);
    return currencies.length > 1 ? [h("p", { class: "hint" }, text.summary.currenciesNote), ...cards] : cards;
  }

  const refresh = () => fillWith(body, load, 5);
  refresh();

  return h(
    "section",
    { class: "panel wide", "aria-labelledby": "summary-title" },
    h("h1", { id: "summary-title" }, text.summary.title),
    h("p", { class: "lead" }, text.summary.lead),
    h(
      "div",
      { class: "filters" },
      h("div", null, h("label", { for: "s-from" }, text.invoices.from), from),
      h("div", null, h("label", { for: "s-to" }, text.invoices.to), to),
    ),
    body,
  );
}
