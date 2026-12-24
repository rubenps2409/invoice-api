import { h, clear } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { money, integer, monthLabel } from "./format.js";
import { store } from "./store.js";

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
    bars(
      summary.by_month.map((m) => ({ label: monthLabel(m.month), amount: m.total_amount, count: m.count })),
      cur,
    ),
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
  const from = h("input", { id: "s-from", type: "date", onchange: () => load() });
  const to = h("input", { id: "s-to", type: "date", onchange: () => load() });
  const body = h("div", { class: "summary-body", "aria-live": "polite" });

  async function load() {
    clear(body).append(h("p", { class: "muted" }, text.invoices.loading));
    try {
      const summary = await request("GET", "/invoices/summary", {
        query: { date_from: from.value, date_to: to.value },
      });
      clear(body);
      if (summary.currencies.length === 0) {
        body.append(h("p", { class: "muted" }, text.summary.empty));
        return;
      }
      if (summary.currencies.length > 1) body.append(h("p", { class: "hint" }, text.summary.currenciesNote));
      body.append(...summary.currencies.map(currencyCard));
    } catch (error) {
      clear(body).append(h("p", { class: "alert", role: "alert" }, explain(error)));
    }
  }

  store
    .load()
    .catch(() => {})
    .then(load);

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
