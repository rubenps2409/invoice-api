// An invoice as a printed slip: who, when and the amounts, with the total ruled off. The result of
// an extraction and the example of the sign-in screen are the same piece.

import { h } from "./dom.js";
import { text } from "./strings.js";
import { money, isoDate, isZero, negate, percent } from "./format.js";
import { reviewBadge, statusBadge } from "./ui.js";

// One row for each rate, with its base when there are several.
function taxRows({ tax_lines: lines, tax_amount: tax, currency }) {
  if (lines.length > 1) {
    return lines.map((line) => [text.fields.taxOn(percent(line.rate), money(line.base_amount, currency)), line.tax_amount]);
  }
  return [[lines.length === 1 ? text.fields.taxAt(percent(lines[0].rate)) : text.fields.tax, tax]];
}

export function slip(invoice, { heading, supplier, category }, ...below) {
  const currency = invoice.currency;
  const fact = (label, value) => (value ? [h("dt", null, label), h("dd", null, value)] : []);
  const amount = (label, value, extra = "") =>
    h("tr", { class: extra }, h("th", { scope: "row" }, label), h("td", null, value));

  const rows = [
    amount(text.fields.base, money(invoice.base_amount, currency)),
    ...taxRows(invoice).map(([label, value]) => amount(label, money(value, currency))),
  ];
  if (!isZero(invoice.withholding_amount)) {
    rows.push(amount(text.fields.withholding, money(negate(invoice.withholding_amount), currency)));
  }
  rows.push(amount(text.fields.total, money(invoice.total_amount, currency), "total"));

  return h(
    "article",
    { class: "slip", "aria-labelledby": "slip-title" },
    h(
      "header",
      { class: "slip-head" },
      h("div", null, h("p", { class: "eyebrow" }, heading), h("h2", { id: "slip-title" }, text.extract.invoiceNo(invoice.number))),
      h("div", { class: "badges" }, statusBadge(invoice.status), reviewBadge(invoice)),
    ),
    h(
      "dl",
      { class: "facts" },
      fact(text.fields.supplier, supplier.name),
      fact(text.fields.taxId, supplier.tax_id),
      fact(text.fields.issued, isoDate(invoice.issue_date)),
      fact(text.fields.category, category),
    ),
    h("table", { class: "amounts" }, h("tbody", null, rows)),
    ...below,
  );
}
