import { h, clear } from "./dom.js";
import { request, explain, download } from "./api.js";
import { text } from "./strings.js";
import { money, isoDate, isZero, negate, integer } from "./format.js";
import { readPref, writePref } from "./prefs.js";
import { store } from "./store.js";
import { alertBox, check, errorBox, loading, reviewBadge, show, statusBadge } from "./ui.js";
import { openDetail } from "./invoice-detail.js";
import { openDuplicates, openTrash } from "./invoice-dialogs.js";

const SEARCH_DELAY_MS = 300;
const PAGE_SIZES = [25, 50, 100];
// Columns that can be hidden; date, number, supplier, total and status always show.
const OPTIONAL_COLUMNS = ["category", "base", "tax", "withholding"];

export function invoicesView(ctx) {
  // The API returns ids: their names are read at the same time as the first page.
  const names = store.load().catch(() => {});
  let filters = {}; // by the name the API gives them
  // On a phone only what fits is shown, until the person chooses.
  const byDefault = window.matchMedia("(max-width: 640px)").matches ? OPTIONAL_COLUMNS : [];
  const hidden = new Set([readPref("hidden-columns") ?? byDefault].flat().filter((c) => OPTIONAL_COLUMNS.includes(c)));
  let pageSize = PAGE_SIZES.includes(readPref("page-size")) ? readPref("page-size") : PAGE_SIZES[0];
  const sorting = { sort: "issue_date", order: "desc" };
  let items = [];
  let total = 0;
  let page = 0;
  let loaded = false;
  let searchTimer = null;
  let asked = 0; // how many times the list was asked for: only the last answer is shown
  let pressed = null; // the button that asked for it, which is drawn again

  const search = h("input", {
    id: "f-q",
    type: "search",
    maxLength: 100,
    placeholder: text.invoices.searchPlaceholder,
    autocomplete: "off",
    oninput: () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => reload(), SEARCH_DELAY_MS);
    },
  });
  const status = h(
    "select",
    { id: "f-status", onchange: () => reload() },
    h("option", { value: "" }, text.invoices.allStatuses),
    Object.entries(text.statuses).map(([value, label]) => h("option", { value }, label)),
  );
  const review = h("input", { id: "f-review", type: "checkbox", onchange: () => reload() });
  const overdue = h("input", { id: "f-overdue", type: "checkbox", onchange: () => reload() });
  const tag = h("input", {
    id: "f-tag",
    type: "text",
    maxLength: 30,
    placeholder: text.invoices.tagPlaceholder,
    autocomplete: "off",
    onchange: () => reload(),
  });
  const from = h("input", { id: "f-from", type: "date", onchange: () => reload() });
  const to = h("input", { id: "f-to", type: "date", onchange: () => reload() });
  const amount = (id) =>
    h("input", { id, type: "number", step: "0.01", inputMode: "decimal", class: "num-input", onchange: () => reload() });
  const min = amount("f-min");
  const max = amount("f-max");
  const reset = h(
    "button",
    {
      class: "btn ghost",
      type: "button",
      onclick: () => {
        for (const control of [search, status, tag, from, to, min, max]) control.value = "";
        for (const box of [review, overdue]) box.checked = false;
        reload();
      },
    },
    text.invoices.reset,
  );
  const exportButton = (label, file) => {
    const button = h("button", { class: "btn ghost small", type: "button", onclick: () => exportAs(file, button) }, label);
    return button;
  };
  const showDetail = (invoice) => openDetail(invoice, { onSaved: fetchPage });
  const actions = [
    h("button", { class: "btn ghost small", type: "button", onclick: () => openDuplicates({ onOpen: showDetail }) }, text.duplicates.button),
    h("button", { class: "btn ghost small", type: "button", onclick: () => openTrash({ onChange: fetchPage }) }, text.invoices.trash),
    exportButton(text.invoices.exportCsv, "invoices.csv"),
    exportButton(text.invoices.exportJson, "invoices.json"),
  ];
  const body = h("div", { class: "list-body", "aria-live": "polite" });
  const exportError = alertBox();

  function readFilters() {
    filters = {
      q: search.value.trim(),
      status: status.value,
      needs_review: review.checked ? "true" : "",
      overdue: overdue.checked ? "true" : "",
      tag: tag.value.trim(),
      date_from: from.value,
      date_to: to.value,
      min_total: min.value,
      max_total: max.value,
    };
  }

  const anyFilter = () => Object.values(filters).some(Boolean);
  const query = (extra) => ({ ...filters, ...sorting, ...extra });

  async function exportAs(file, button) {
    show(exportError, "");
    button.disabled = true;
    try {
      await download(`/invoices/${file.replace("invoices", "export")}`, { query: query(), filename: file });
    } catch (error) {
      show(exportError, explain(error));
    } finally {
      button.disabled = false;
    }
  }

  function sortHeader(label, key, extraClass = "") {
    const active = sorting.sort === key;
    const direction = active ? (sorting.order === "asc" ? "ascending" : "descending") : "none";
    return h(
      "th",
      { scope: "col", class: extraClass, "aria-sort": direction },
      h(
        "button",
        {
          id: `sort-${key}`,
          class: "sort-btn",
          type: "button",
          onclick: () => {
            if (sorting.sort === key) sorting.order = sorting.order === "asc" ? "desc" : "asc";
            else Object.assign(sorting, { sort: key, order: key === "issue_date" || key === "total_amount" ? "desc" : "asc" });
            reload();
          },
        },
        label,
        h("span", { "aria-hidden": "true", class: "sort-mark" }, active ? (sorting.order === "asc" ? " ▲" : " ▼") : ""),
      ),
    );
  }

  // Past its due date and still owed (the API applies the same rule to the overdue filter).
  function isOverdue(invoice) {
    return (
      invoice.due_date !== null &&
      invoice.due_date < new Date().toISOString().slice(0, 10) &&
      (invoice.status === "pending" || invoice.status === "partially_paid")
    );
  }

  const optional = (column, tag, props, ...content) => (hidden.has(column) ? null : h(tag, props, ...content));

  function row(invoice) {
    const cur = invoice.currency;
    return h(
      "tr",
      { class: invoice.needs_review ? "flagged" : "" },
      h("td", { class: "nowrap" }, isoDate(invoice.issue_date)),
      h(
        "td",
        { class: "mono" },
        h("button", { id: `invoice-${invoice.id}`, class: "link", type: "button", onclick: () => showDetail(invoice) }, invoice.number),
        invoice.tags.length > 0
          ? h("div", { class: "tags" }, invoice.tags.map((name) => h("span", { class: "tag" }, name)))
          : null,
      ),
      h("td", null, store.supplierName(invoice.supplier_id)),
      optional("category", "td", {}, store.categoryName(invoice.category_id) ?? h("span", { class: "muted" }, "—")),
      optional("base", "td", { class: "num" }, money(invoice.base_amount, cur)),
      optional("tax", "td", { class: "num" }, money(invoice.tax_amount, cur)),
      optional(
        "withholding",
        "td",
        { class: "num" },
        isZero(invoice.withholding_amount)
          ? h("span", { class: "muted" }, "—")
          : money(negate(invoice.withholding_amount), cur),
      ),
      h("td", { class: "num strong" }, money(invoice.total_amount, cur)),
      h("td", null, h(
          "div",
          { class: "badges" },
          statusBadge(invoice.status),
          isOverdue(invoice) ? h("span", { class: "badge overdue", title: text.invoices.due(isoDate(invoice.due_date)) }, text.invoices.overdue) : null,
          reviewBadge(invoice),
        )),
    );
  }

  function pager() {
    const pages = Math.max(1, Math.ceil(total / pageSize));
    const first = total === 0 ? 0 : page * pageSize + 1;
    const last = Math.min(total, (page + 1) * pageSize);
    return h(
      "div",
      { class: "pager" },
      h("span", { class: "muted" }, text.invoices.range(integer(first), integer(last), integer(total))),
      h(
        "div",
        { class: "actions" },
        h("button", { id: "page-previous", class: "btn ghost small", type: "button", disabled: page === 0, onclick: () => goTo(page - 1) }, text.invoices.previous),
        h("span", { class: "muted" }, text.invoices.pageOf(page + 1, pages)),
        h("button", { id: "page-next", class: "btn ghost small", type: "button", disabled: page + 1 >= pages, onclick: () => goTo(page + 1) }, text.invoices.next),
      ),
    );
  }

  // The keyboard stays where it was: on the same button, or on its pair at the last page.
  function focusPressed() {
    if (pressed && document.activeElement === document.body) {
      const ids = pressed.startsWith("page-") ? [pressed, "page-previous", "page-next"] : [pressed];
      ids.map((id) => document.getElementById(id)).find((button) => button && !button.disabled)?.focus();
    }
    pressed = null;
  }

  function draw({ error } = {}) {
    if (body.contains(document.activeElement)) pressed = document.activeElement.id || null;
    clear(body);
    if (error) {
      body.append(errorBox(error, reload));
      return;
    }
    if (!loaded) {
      body.append(loading(6));
      return;
    }
    if (items.length === 0) {
      body.append(
        h(
          "div",
          { class: "empty" },
          h("p", null, anyFilter() ? text.invoices.empty : text.invoices.emptyFirst),
          anyFilter()
            ? null
            : h("button", { class: "btn primary", type: "button", onclick: () => ctx.go("extract") }, text.invoices.goExtract),
        ),
      );
      return;
    }
    const c = text.invoices.columns;
    body.append(
      h(
        "div",
        { class: "table-wrap" },
        h(
          "table",
          { class: "grid" },
          h("caption", { class: "sr-only" }, text.invoices.title),
          h(
            "thead",
            null,
            h(
              "tr",
              null,
              sortHeader(c.date, "issue_date"),
              sortHeader(c.number, "number"),
              h("th", { scope: "col" }, c.supplier),
              optional("category", "th", { scope: "col" }, c.category),
              optional("base", "th", { scope: "col", class: "num" }, c.base),
              optional("tax", "th", { scope: "col", class: "num" }, c.tax),
              optional("withholding", "th", { scope: "col", class: "num" }, c.withholding),
              sortHeader(c.total, "total_amount", "num"),
              h("th", { scope: "col" }, c.status),
            ),
          ),
          h("tbody", null, items.map(row)),
        ),
      ),
      pager(),
    );
    focusPressed();
  }

  async function fetchPage() {
    asked += 1;
    const mine = asked;
    try {
      const [result] = await Promise.all([
        request("GET", "/invoices", { query: query({ skip: page * pageSize, limit: pageSize }), withTotal: true }),
        names,
      ]);
      if (mine !== asked) return;
      items = result.items;
      total = result.total;
      // Deleting the last invoice of the last page leaves it empty: step back.
      if (items.length === 0 && page > 0 && total > 0) {
        page = Math.max(0, Math.ceil(total / pageSize) - 1);
        return fetchPage();
      }
      loaded = true;
      draw();
    } catch (error) {
      if (mine === asked) draw({ error: explain(error) });
    }
  }

  function goTo(next) {
    page = next;
    fetchPage();
  }

  function reload() {
    readFilters();
    page = 0;
    items = [];
    loaded = false;
    draw();
    fetchPage();
  }

  function viewOptions() {
    const size = h(
      "select",
      {
        id: "v-size",
        onchange: () => {
          pageSize = Number(size.value);
          writePref("page-size", pageSize);
          reload();
        },
      },
      PAGE_SIZES.map((n) => h("option", { value: String(n), selected: n === pageSize }, String(n))),
    );
    const column = (name) => {
      const box = h("input", {
        id: `v-${name}`,
        type: "checkbox",
        checked: !hidden.has(name),
        onchange: () => {
          if (box.checked) hidden.delete(name);
          else hidden.add(name);
          writePref("hidden-columns", [...hidden]);
          draw();
        },
      });
      return check(box, text.invoices.columns[name]);
    };
    return h(
      "details",
      { class: "more-options" },
      h("summary", null, text.invoices.moreOptions),
      h(
        "div",
        { class: "filters" },
        h("div", null, h("label", { for: "f-min" }, text.invoices.minTotal), min),
        h("div", null, h("label", { for: "f-max" }, text.invoices.maxTotal), max),
        h("div", null, h("label", { for: "v-size" }, text.invoices.pageSize), size),
        h("fieldset", { class: "choices" }, h("legend", null, text.invoices.showColumns), OPTIONAL_COLUMNS.map(column)),
      ),
    );
  }

  reload();

  return h(
    "section",
    { class: "panel wide", "aria-labelledby": "invoices-title" },
    h(
      "div",
      { class: "title-row" },
      h("h1", { id: "invoices-title" }, text.invoices.title),
      h("div", { class: "actions" }, actions),
    ),
    exportError,
    h(
      "div",
      { class: "filters" },
      h("div", { class: "grow" }, h("label", { for: "f-q" }, text.invoices.search), search),
      h("div", null, h("label", { for: "f-status" }, text.invoices.status), status),
      h("div", null, h("label", { for: "f-tag" }, text.invoices.tag), tag),
      h("div", null, h("label", { for: "f-from" }, text.invoices.from), from),
      h("div", null, h("label", { for: "f-to" }, text.invoices.to), to),
      check(review, text.invoices.onlyReview),
      check(overdue, text.invoices.onlyOverdue),
      reset,
    ),
    viewOptions(),
    body,
  );
}
