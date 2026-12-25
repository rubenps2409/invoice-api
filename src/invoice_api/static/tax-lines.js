// The rows of the invoice dialog that edit its tax by rate.

import { h } from "./dom.js";
import { text } from "./strings.js";
import { forInput, typedAmount, typedNumber } from "./format.js";

const COLUMNS = ["rate", "base_amount", "tax_amount"];

const byRate = (a, b) => Number(b.rate) - Number(a.rate);

function same(before, now) {
  const [a, b] = [[...before].sort(byRate), [...now].sort(byRate)];
  return a.length === b.length && a.every((line, i) => COLUMNS.every((name) => b[i][name] !== "" && Number(line[name]) === Number(b[i][name])));
}

export function taxLinesEditor(lines) {
  const labels = { rate: `${text.fields.rate} (%)`, base_amount: text.fields.base, tax_amount: text.fields.tax };
  const rows = h("tbody");
  const head = h(
    "thead",
    null,
    h("tr", null, COLUMNS.map((name) => h("th", { scope: "col" }, labels[name])), h("td")),
  );
  const add = h("button", { class: "btn ghost small", type: "button", onclick: () => addRow().focus() }, text.detail.addRate);

  function draw() {
    head.hidden = rows.children.length === 0;
  }

  function addRow(line) {
    const inputs = COLUMNS.map((name) =>
      h("input", {
        type: "text",
        name,
        inputMode: "decimal",
        class: "mono num-input",
        value: line ? forInput(name === "rate" ? Number(line.rate) : line[name]) : "",
        required: true,
        autocomplete: "off",
        "aria-label": labels[name],
      }),
    );
    const remove = h(
      "button",
      {
        class: "chip-btn",
        type: "button",
        "aria-label": text.detail.removeRate,
        onclick: () => {
          row.remove();
          draw();
          add.focus();
        },
      },
      "✕",
    );
    const row = h("tr", null, [...inputs, remove].map((control) => h("td", null, control)));
    rows.append(row);
    draw();
    return inputs[0];
  }

  function read() {
    return [...rows.children].map((row) =>
      Object.fromEntries([...row.querySelectorAll("input")].map((input) => [input.name, input.name === "rate" ? typedNumber(input.value) : typedAmount(input.value)])),
    );
  }

  lines.forEach(addRow);
  draw();

  return {
    // Null when nothing was changed, so that it is not sent.
    changed: () => (same(lines, read()) ? null : read()),
    node: h(
      "fieldset",
      { class: "tax-lines" },
      h("legend", null, text.detail.taxLines),
      h("p", { class: "hint" }, text.detail.taxLinesHint),
      h("table", null, head, rows),
      add,
    ),
  };
}
