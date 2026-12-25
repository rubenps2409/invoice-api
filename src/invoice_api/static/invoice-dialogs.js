// The dialogs that open from the invoice list: the trash and the possible duplicates.

import { h, clear } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { money, isoDate } from "./format.js";
import { features } from "./features.js";
import { store } from "./store.js";
import { openDialog } from "./dialog.js";
import { alertBox, confirmButton, loading, show } from "./ui.js";

// Deleted invoices, restorable for a while. `onChange` runs when the list behind changed.
export async function openTrash({ onChange }) {
  const error = alertBox();
  const list = h("div", { "aria-live": "polite" }, loading());
  openDialog({
    title: text.invoices.trashTitle,
    content: [h("p", { class: "hint" }, text.invoices.trashLead(features.trash_retention_days)), error, list],
  });

  async function refresh() {
    const deleted = await request("GET", "/invoices/trash");
    clear(list).append(
      deleted.length === 0 ? h("p", { class: "muted" }, text.invoices.trashEmpty) : h("ul", { class: "plain trash" }, deleted.map(item)),
    );
  }

  async function attempt(action) {
    show(error, "");
    try {
      await action();
      await refresh();
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  function item(deleted) {
    const path = `/invoices/trash/${encodeURIComponent(deleted.id)}`;
    return h(
      "li",
      null,
      h("strong", { class: "mono" }, deleted.number),
      ` · ${store.supplierName(deleted.supplier_id)} · ${money(deleted.total_amount, deleted.currency)} · `,
      text.invoices.expires(isoDate(deleted.expires_at.slice(0, 10))),
      h(
        "div",
        { class: "actions" },
        h(
          "button",
          {
            class: "btn ghost small",
            type: "button",
            onclick: () =>
              attempt(async () => {
                await request("POST", `${path}/restore`);
                await onChange();
              }),
          },
          text.invoices.restore,
        ),
        confirmButton({
          label: text.invoices.deleteForever,
          confirmLabel: text.invoices.deleteForeverConfirm,
          onConfirm: () => attempt(() => request("DELETE", path)),
        }),
      ),
    );
  }

  await attempt(async () => {});
}

// Pairs that look like the same invoice entered twice. `onOpen(invoice)` shows one.
export async function openDuplicates({ onOpen }) {
  const list = h("div", { "aria-live": "polite" }, loading());
  const dialog = openDialog({
    title: text.duplicates.title,
    content: [h("p", { class: "hint" }, text.duplicates.lead), list],
  });
  const one = (invoice) =>
    h(
      "button",
      {
        class: "link mono",
        type: "button",
        onclick: () => {
          dialog.close();
          onOpen(invoice);
        },
      },
      invoice.number,
    );
  try {
    const pairs = await request("GET", "/invoices/duplicates");
    clear(list).append(
      pairs.length === 0
        ? h("p", { class: "muted" }, text.duplicates.empty)
        : h(
            "ul",
            { class: "plain trash" },
            pairs.map(({ first, second }) =>
              h(
                "li",
                null,
                `${store.supplierName(first.supplier_id)} · ${money(first.total_amount, first.currency)}: `,
                one(first),
                ` (${isoDate(first.issue_date)}) · `,
                one(second),
                ` (${isoDate(second.issue_date)})`,
              ),
            ),
          ),
    );
  } catch (failure) {
    clear(list).append(h("p", { class: "alert", role: "alert" }, explain(failure)));
  }
}
