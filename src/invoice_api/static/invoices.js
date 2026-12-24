import { h, clear } from "./dom.js";
import { request, explain, download } from "./api.js";
import { text } from "./strings.js";
import { money, isoDate, isZero, negate, integer, dateTime } from "./format.js";
import { store } from "./store.js";
import { statusBadge, reviewBadge, reasonsText, confirmButton, field, alertBox, show } from "./ui.js";

const PAGE_SIZE = 25;
const SEARCH_DELAY_MS = 300;
const AMOUNT_FIELDS = ["base_amount", "tax_amount", "withholding_amount", "total_amount"];

// The same rules as the API (STATUS_TRANSITIONS in models/invoice.py); the API has the last word.
const TRANSITIONS = {
  pending: ["partially_paid", "paid", "cancelled"],
  partially_paid: ["pending", "paid", "cancelled"],
  paid: ["partially_paid", "cancelled"],
  cancelled: [],
};

function canMoveTo(from, to) {
  return Object.hasOwn(TRANSITIONS, from) && TRANSITIONS[from].includes(to);
}

export function invoicesView(ctx) {
  const filters = { q: "", status: "", needsReview: false, from: "", to: "" };
  const sorting = { sort: "issue_date", order: "desc" };
  let items = [];
  let total = 0;
  let page = 0;
  let loaded = false;
  let searchTimer = null;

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
  const from = h("input", { id: "f-from", type: "date", onchange: () => reload() });
  const to = h("input", { id: "f-to", type: "date", onchange: () => reload() });
  const reset = h(
    "button",
    {
      class: "btn ghost",
      type: "button",
      onclick: () => {
        search.value = "";
        status.value = "";
        review.checked = false;
        from.value = "";
        to.value = "";
        reload();
      },
    },
    text.invoices.reset,
  );
  const exporting = h("button", { class: "btn ghost", type: "button", onclick: () => exportCsv() }, text.invoices.exportCsv);
  const body = h("div", { class: "list-body", "aria-live": "polite" });
  const exportError = alertBox();

  function readFilters() {
    filters.q = search.value.trim();
    filters.status = status.value;
    filters.needsReview = review.checked;
    filters.from = from.value;
    filters.to = to.value;
  }

  const anyFilter = () => Boolean(filters.q || filters.status || filters.needsReview || filters.from || filters.to);

  function query(extra = {}) {
    return {
      q: filters.q,
      status: filters.status,
      needs_review: filters.needsReview ? "true" : "",
      date_from: filters.from,
      date_to: filters.to,
      sort: sorting.sort,
      order: sorting.order,
      ...extra,
    };
  }

  async function exportCsv() {
    show(exportError, "");
    exporting.disabled = true;
    try {
      await download("/invoices/export.csv", { query: query(), filename: "invoices.csv" });
    } catch (error) {
      show(exportError, explain(error));
    } finally {
      exporting.disabled = false;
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

  function row(invoice) {
    const cur = invoice.currency;
    return h(
      "tr",
      { class: invoice.needs_review ? "flagged" : "" },
      h("td", { class: "nowrap" }, isoDate(invoice.issue_date)),
      h(
        "td",
        { class: "mono" },
        h("button", { class: "link", type: "button", onclick: () => openDetail(invoice) }, invoice.number),
      ),
      h("td", null, store.supplierName(invoice.supplier_id)),
      h("td", null, store.categoryName(invoice.category_id) ?? h("span", { class: "muted" }, "—")),
      h("td", { class: "num" }, money(invoice.base_amount, cur)),
      h("td", { class: "num" }, money(invoice.tax_amount, cur)),
      h(
        "td",
        { class: "num" },
        isZero(invoice.withholding_amount)
          ? h("span", { class: "muted" }, "—")
          : money(negate(invoice.withholding_amount), cur),
      ),
      h("td", { class: "num strong" }, money(invoice.total_amount, cur)),
      h("td", null, h("div", { class: "badges" }, statusBadge(invoice.status), reviewBadge(invoice))),
    );
  }

  function pager() {
    const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    const first = total === 0 ? 0 : page * PAGE_SIZE + 1;
    const last = Math.min(total, (page + 1) * PAGE_SIZE);
    return h(
      "div",
      { class: "pager" },
      h("span", { class: "muted" }, text.invoices.range(integer(first), integer(last), integer(total))),
      h(
        "div",
        { class: "actions" },
        h("button", { class: "btn ghost small", type: "button", disabled: page === 0, onclick: () => goTo(page - 1) }, text.invoices.previous),
        h("span", { class: "muted" }, text.invoices.pageOf(page + 1, pages)),
        h("button", { class: "btn ghost small", type: "button", disabled: page + 1 >= pages, onclick: () => goTo(page + 1) }, text.invoices.next),
      ),
    );
  }

  function draw({ error } = {}) {
    clear(body);
    if (error) {
      body.append(h("p", { class: "alert", role: "alert" }, error));
      return;
    }
    if (!loaded) {
      body.append(h("p", { class: "muted" }, text.invoices.loading));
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
              h("th", { scope: "col" }, c.category),
              h("th", { scope: "col", class: "num" }, c.base),
              h("th", { scope: "col", class: "num" }, c.tax),
              h("th", { scope: "col", class: "num" }, c.withholding),
              sortHeader(c.total, "total_amount", "num"),
              h("th", { scope: "col" }, c.status),
            ),
          ),
          h("tbody", null, items.map(row)),
        ),
      ),
      pager(),
    );
  }

  async function fetchPage() {
    try {
      const result = await request("GET", "/invoices", {
        query: query({ skip: page * PAGE_SIZE, limit: PAGE_SIZE }),
        withTotal: true,
      });
      items = result.items;
      total = result.total;
      // Deleting the last invoice of the last page leaves it empty: step back.
      if (items.length === 0 && page > 0 && total > 0) {
        page = Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
        return fetchPage();
      }
      loaded = true;
      draw();
    } catch (error) {
      draw({ error: explain(error) });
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

  // --- the detail of one invoice ---------------------------------------------------------

  function openDetail(invoice) {
    const error = alertBox();
    const inputs = {
      number: h("input", { id: "d-number", type: "text", maxLength: 100, value: invoice.number, required: true }),
      issue_date: h("input", { id: "d-date", type: "date", value: invoice.issue_date, required: true }),
      currency: h("input", { id: "d-currency", type: "text", maxLength: 3, value: invoice.currency, required: true, class: "mono" }),
      supplier_id: h(
        "select",
        { id: "d-supplier" },
        [...store.suppliers.values()]
          .sort((a, b) => a.name.localeCompare(b.name))
          .map((s) => h("option", { value: String(s.id), selected: s.id === invoice.supplier_id }, s.name)),
      ),
      category_id: h(
        "select",
        { id: "d-category" },
        h("option", { value: "" }, text.fields.none),
        [...store.categories.values()]
          .sort((a, b) => a.name.localeCompare(b.name))
          .map((c) => h("option", { value: String(c.id), selected: c.id === invoice.category_id }, c.name)),
      ),
      status: h(
        "select",
        { id: "d-status" },
        Object.entries(text.statuses)
          .filter(([value]) => value === invoice.status || canMoveTo(invoice.status, value))
          .map(([value, label]) => h("option", { value, selected: value === invoice.status }, label)),
      ),
    };
    for (const name of AMOUNT_FIELDS) {
      inputs[name] = h("input", {
        id: `d-${name}`,
        type: "text",
        inputMode: "decimal",
        class: "mono num-input",
        value: invoice[name],
        required: true,
        autocomplete: "off",
      });
    }
    inputs.supplier_id.value = String(invoice.supplier_id);
    inputs.category_id.value = invoice.category_id === null ? "" : String(invoice.category_id);

    const dialog = h("dialog", { class: "dialog", "aria-labelledby": "detail-title" });
    const save = h("button", { class: "btn primary", type: "submit" }, text.detail.save);

    function current() {
      return {
        number: inputs.number.value.trim(),
        issue_date: inputs.issue_date.value,
        currency: inputs.currency.value.trim().toUpperCase(),
        supplier_id: Number(inputs.supplier_id.value),
        category_id: inputs.category_id.value === "" ? null : Number(inputs.category_id.value),
        status: inputs.status.value,
        ...Object.fromEntries(AMOUNT_FIELDS.map((name) => [name, inputs[name].value.trim()])),
      };
    }

    // Only what the person changed is sent, so a stale form never overwrites other fields.
    function changes() {
      const now = current();
      const out = {};
      for (const [name, value] of Object.entries(now)) {
        const before = invoice[name];
        const same = AMOUNT_FIELDS.includes(name) ? Number(value) === Number(before) && value !== "" : value === before;
        if (!same) out[name] = value;
      }
      return out;
    }

    async function onSave(event) {
      event.preventDefault();
      show(error, "");
      const body = changes();
      if (Object.keys(body).length === 0) {
        dialog.close();
        return;
      }
      save.disabled = true;
      try {
        await request("PATCH", `/invoices/${invoice.id}`, { json: body });
        dialog.close();
        ctx.refreshUsage();
        await fetchPage();
      } catch (failure) {
        show(error, explain(failure));
        save.disabled = false;
      }
    }

    async function onConfirm() {
      try {
        await request("POST", `/invoices/${invoice.id}/review`);
        dialog.close();
        await fetchPage();
      } catch (failure) {
        show(error, explain(failure));
      }
    }

    async function onDelete() {
      try {
        await request("DELETE", `/invoices/${invoice.id}`);
        dialog.close();
        await fetchPage();
      } catch (failure) {
        show(error, explain(failure));
      }
    }

    const reviewBox = invoice.needs_review
      ? h(
          "div",
          { class: "review-box", role: "note" },
          h("strong", null, text.review.title),
          h("p", null, text.review.explain),
          h("p", { class: "hint" }, reasonsText(invoice.review_reasons)),
          h("button", { class: "btn small", type: "button", onclick: onConfirm }, text.review.confirm),
        )
      : null;

    dialog.append(
      h(
        "form",
        { class: "detail-form", onsubmit: onSave },
        h(
          "header",
          { class: "dialog-head" },
          h("h2", { id: "detail-title" }, text.extract.invoiceNo(invoice.number)),
          h("button", { class: "btn ghost small", type: "button", onclick: () => dialog.close(), "aria-label": text.common.close }, "✕"),
        ),
        h(
          "p",
          { class: "muted" },
          invoice.extracted ? text.detail.fromExtraction : text.detail.manual,
          " · ",
          dateTime(invoice.created_at),
        ),
        reviewBox,
        h(
          "div",
          { class: "grid-2" },
          field(text.fields.number, inputs.number, { id: "d-number" }),
          field(text.fields.issued, inputs.issue_date, { id: "d-date" }),
          field(text.fields.supplier, inputs.supplier_id, { id: "d-supplier" }),
          field(text.fields.category, inputs.category_id, { id: "d-category" }),
          field(text.fields.base, inputs.base_amount, { id: "d-base_amount" }),
          field(text.fields.tax, inputs.tax_amount, { id: "d-tax_amount" }),
          field(text.fields.withholding, inputs.withholding_amount, { id: "d-withholding_amount", hint: text.detail.withholdingHint }),
          field(text.fields.total, inputs.total_amount, { id: "d-total_amount" }),
          field(text.fields.currency, inputs.currency, { id: "d-currency" }),
          field(text.fields.status, inputs.status, { id: "d-status" }),
        ),
        h("p", { class: "hint" }, text.detail.checkHint),
        error,
        h(
          "footer",
          { class: "dialog-foot" },
          confirmButton({ label: text.detail.delete, confirmLabel: text.detail.deleteConfirm, onConfirm: onDelete }),
          h("div", { class: "actions" }, h("button", { class: "btn ghost", type: "button", onclick: () => dialog.close() }, text.common.cancel), save),
        ),
      ),
    );
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog);
    dialog.showModal();
  }

  // Names first (the API returns ids), then the first page.
  store
    .load()
    .catch(() => {})
    .then(reload);

  return h(
    "section",
    { class: "panel wide", "aria-labelledby": "invoices-title" },
    h(
      "div",
      { class: "title-row" },
      h("h1", { id: "invoices-title" }, text.invoices.title),
      exporting,
    ),
    exportError,
    h(
      "div",
      { class: "filters" },
      h("div", { class: "grow" }, h("label", { for: "f-q" }, text.invoices.search), search),
      h("div", null, h("label", { for: "f-status" }, text.invoices.status), status),
      h("div", null, h("label", { for: "f-from" }, text.invoices.from), from),
      h("div", null, h("label", { for: "f-to" }, text.invoices.to), to),
      h("div", { class: "check" }, review, h("label", { for: "f-review" }, text.invoices.onlyReview)),
      reset,
    ),
    body,
  );
}
