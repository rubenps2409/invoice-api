import { h, clear, focusHeading } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { money, isoDate, isZero, negate, fileSize, integer } from "./format.js";
import { store } from "./store.js";
import { features } from "./features.js";
import { statusBadge, reviewBadge, reasonsText } from "./ui.js";
import { SAMPLES } from "./samples.js";
import { batchForm, resultsList } from "./batch.js";

function slip(invoice, { onAnother, onViewAll, onConfirm }) {
  const supplier = store.suppliers.get(invoice.supplier_id);
  const category = store.categoryName(invoice.category_id);
  const currency = invoice.currency;
  const title = h("h2", { id: "slip-title" }, text.extract.invoiceNo(invoice.number));

  const fact = (label, value) => [h("dt", null, label), h("dd", null, value)];
  const amount = (label, value, extra = "") =>
    h("tr", { class: extra }, h("th", { scope: "row" }, label), h("td", null, value));

  const rows = [
    amount(text.fields.base, money(invoice.base_amount, currency)),
    amount(text.fields.tax, money(invoice.tax_amount, currency)),
  ];
  if (!isZero(invoice.withholding_amount)) {
    rows.push(amount(text.fields.withholding, money(negate(invoice.withholding_amount), currency)));
  }
  rows.push(amount(text.fields.total, money(invoice.total_amount, currency), "total"));

  const review = invoice.needs_review
    ? h(
        "div",
        { class: "review-box", role: "note" },
        h("strong", null, text.review.title),
        h("p", null, text.review.explain),
        h("p", { class: "hint" }, reasonsText(invoice.review_reasons)),
        h("button", { class: "btn small", type: "button", onclick: onConfirm }, text.review.confirm),
      )
    : null;

  return h(
    "article",
    { class: "slip", "aria-labelledby": "slip-title" },
    h(
      "header",
      { class: "slip-head" },
      h("div", null, h("p", { class: "eyebrow" }, text.extract.resultTitle), title),
      h("div", { class: "badges" }, statusBadge(invoice.status), reviewBadge(invoice)),
    ),
    h(
      "dl",
      { class: "facts" },
      fact(text.fields.supplier, supplier?.name ?? store.supplierName(invoice.supplier_id)),
      supplier?.tax_id ? fact(text.fields.taxId, supplier.tax_id) : [],
      fact(text.fields.issued, isoDate(invoice.issue_date)),
      fact(text.fields.category, category ?? text.fields.none),
    ),
    h("table", { class: "amounts" }, h("tbody", null, rows)),
    review,
    h("p", { class: "checked" }, text.extract.checked),
    h(
      "div",
      { class: "actions" },
      h("button", { class: "btn primary", type: "button", onclick: onViewAll }, text.extract.viewAll),
      h("button", { class: "btn ghost", type: "button", onclick: onAnother }, text.extract.clear),
    ),
  );
}

export function extractView(ctx) {
  let sampleIndex = 0;
  const maxChars = features.max_invoice_text_chars;

  const input = h("textarea", {
    id: "invoice-text",
    rows: 12,
    maxLength: maxChars,
    placeholder: text.extract.placeholder,
    spellcheck: false,
    "aria-describedby": "counter",
  });
  const counter = h("span", { id: "counter", class: "counter" }, text.extract.counter(0, maxChars));
  const result = h("div", { class: "result", "aria-live": "polite" });
  const submit = h("button", { class: "btn primary", type: "submit" }, text.extract.submit);
  const sample = h(
    "button",
    {
      class: "btn ghost",
      type: "button",
      onclick: () => {
        input.value = SAMPLES[sampleIndex % SAMPLES.length];
        sampleIndex += 1;
        updateCounter();
        input.focus();
      },
    },
    text.extract.sample,
  );

  let chosen = [];
  const fileInput = h("input", {
    id: "invoice-file",
    class: "file-input",
    type: "file",
    accept: "application/pdf,.pdf",
    multiple: true,
    "aria-describedby": "file-lead",
  });
  const fileName = h("span", { class: "file-name" });
  const fileError = h("p", { class: "alert", role: "alert", hidden: true });
  const removeFile = h(
    "button",
    { class: "btn ghost", type: "button", hidden: true, onclick: () => pick([]) },
    text.extract.removeFile,
  );
  const submitPdf = h("button", { class: "btn primary", type: "submit", disabled: true }, text.extract.submitPdf);
  const drop = h(
    "label",
    { class: "dropzone", for: "invoice-file" },
    h("strong", null, text.extract.drop),
    fileName,
  );

  // A PDF starts with "%PDF-". The server checks it again; this only saves a round trip.
  async function validPdf(file) {
    if (file.size > features.max_upload_bytes) return text.errors.fileTooLarge(fileSize(features.max_upload_bytes));
    try {
      const head = await file.slice(0, 1024).text();
      if (!head.includes("%PDF-")) return text.errors.notPdf;
    } catch {
      return text.errors.notPdf;
    }
    return null;
  }

  async function pick(files) {
    fileError.hidden = true;
    chosen = [];
    fileName.textContent = "";
    removeFile.hidden = true;
    submitPdf.disabled = true;
    if (files.length === 0) {
      fileInput.value = "";
      return;
    }
    let problem = files.length > features.max_batch_items ? text.batch.tooMany(files.length, features.max_batch_items) : null;
    for (const file of files) {
      if (problem) break;
      problem = await validPdf(file);
      if (problem && files.length > 1) problem = `${file.name}: ${problem}`;
    }
    if (problem) {
      fileError.textContent = problem;
      fileError.hidden = false;
      fileInput.value = "";
      return;
    }
    chosen = files;
    fileName.textContent = files.map((file) => `${file.name} · ${fileSize(file.size)}`).join(", ");
    removeFile.hidden = false;
    submitPdf.disabled = false;
  }

  fileInput.addEventListener("change", () => pick([...fileInput.files]));
  for (const type of ["dragenter", "dragover"]) {
    drop.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.add("over");
    });
  }
  for (const type of ["dragleave", "drop"]) {
    drop.addEventListener(type, () => drop.classList.remove("over"));
  }
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    pick([...(event.dataTransfer?.files ?? [])]);
  });

  function updateCounter() {
    counter.textContent = text.extract.counter(input.value.length, maxChars);
  }
  input.addEventListener("input", updateCounter);

  function setBusy(busy) {
    submit.disabled = busy;
    submitPdf.disabled = busy || chosen.length === 0;
    fileInput.disabled = busy;
    removeFile.disabled = busy;
    sample.disabled = busy;
    input.readOnly = busy;
    batch.setBusy(busy);
  }

  function show(...nodes) {
    clear(result).append(...nodes);
  }

  function working() {
    show(
      h(
        "div",
        { class: "working", role: "status" },
        h("span", { class: "spinner", "aria-hidden": "true" }),
        h("div", null, h("strong", null, text.extract.working), h("p", { class: "hint" }, text.extract.workingHint)),
      ),
    );
  }

  function failure(message) {
    show(h("p", { class: "alert", role: "alert" }, message));
  }

  async function run(event) {
    event.preventDefault();
    const body = input.value.trim();
    if (!body) {
      failure(text.extract.empty);
      input.focus();
      return;
    }
    await extract({ path: "/invoices/extract", json: { text: body } });
  }

  async function runPdf(event) {
    event.preventDefault();
    if (chosen.length === 0) failure(text.errors.pickPdf);
    else if (chosen.length === 1) await extract({ path: "/invoices/extract-file", file: chosen[0] });
    else await extractFiles(chosen);
  }

  // Several inputs: a list of results that grows, instead of one slip.
  async function many(total, work) {
    const results = resultsList();
    setBusy(true);
    working();
    result.append(results.node);
    results.progress(total);
    try {
      await work(results);
    } finally {
      result.querySelector(".working")?.remove();
      results.finish();
      ctx.refreshUsage();
      setBusy(false);
    }
  }

  // The names of suppliers that an extraction has just created.
  const loadNames = () => store.load().catch(() => {});

  function extractFiles(files) {
    return many(files.length, async (results) => {
      for (const file of files) {
        try {
          const { items: invoice, replay } = await requestExtraction("/invoices/extract-file", { file });
          await loadNames();
          results.success(file.name, invoice, replay);
        } catch (error) {
          results.failure(file.name, error);
          if (error?.status === 401) break;
        }
        results.progress(files.length);
      }
    });
  }

  function extractTexts(texts) {
    return many(texts.length, async (results) => {
      try {
        const answer = await request("POST", "/invoices/extract-batch", { json: { texts } });
        await loadNames();
        for (const item of answer.results) {
          if (item.invoice) results.success("", item.invoice, item.replay);
          else results.failure(text.batch.item(item.index + 1), item);
        }
        batch.clear();
      } catch (error) {
        results.failure(text.batch.title, error);
      }
    });
  }

  async function confirmInvoice(invoice) {
    try {
      const updated = await request("POST", `/invoices/${invoice.id}/review`);
      showSlip(updated, { replay: false });
    } catch (error) {
      failure(explain(error));
    }
  }

  function showSlip(invoice, { replay }) {
    const notes = [];
    if (replay) notes.push(h("p", { class: "info", role: "status" }, text.extract.replay));
    show(
      ...notes,
      slip(invoice, {
        onAnother: () => {
          clear(result);
          pick([]);
          input.value = "";
          updateCounter();
          input.focus();
        },
        onViewAll: () => ctx.go("invoices"),
        onConfirm: () => confirmInvoice(invoice),
      }),
    );
    focusHeading(result.querySelector("#slip-title"));
  }

  async function extract({ path, ...payload }) {
    setBusy(true);
    working();
    try {
      const { items: invoice, replay } = await requestExtraction(path, payload);
      await loadNames(); // without them the slip falls back to ids
      ctx.refreshUsage();
      showSlip(invoice, { replay });
    } catch (error) {
      ctx.refreshUsage();
      failure(explain(error, { action: "extract" }));
    } finally {
      setBusy(false);
    }
  }

  const batch = batchForm({ max: features.max_batch_items, onSubmit: extractTexts, onError: failure });

  return h(
    "section",
    { class: "panel", "aria-labelledby": "extract-title" },
    h("h1", { id: "extract-title" }, text.extract.title),
    h("p", { class: "lead" }, text.extract.lead),
    h("p", { class: "privacy" }, text.extract.privacy),
    h(
      "form",
      { class: "extract-form", onsubmit: run },
      h("label", { for: "invoice-text" }, text.extract.label),
      input,
      h("div", { class: "form-foot" }, counter, h("div", { class: "actions" }, sample, submit)),
    ),
    h(
      "form",
      { class: "extract-form pdf-form", onsubmit: runPdf },
      h("h2", { class: "subhead" }, text.extract.orPdf),
      h("p", { class: "hint", id: "file-lead" }, text.extract.pdfLead(features.max_scanned_pdf_pages, fileSize(features.max_upload_bytes))),
      fileInput,
      drop,
      fileError,
      h("div", { class: "form-foot" }, h("span"), h("div", { class: "actions" }, removeFile, submitPdf)),
    ),
    batch.node,
    result,
  );
}

// The server answers 200 (not 201) with this header when the same input was already extracted.
async function requestExtraction(path, payload) {
  const invoice = await request("POST", path, { ...payload, withMeta: true });
  return { items: invoice.data, replay: invoice.status === 200 };
}
