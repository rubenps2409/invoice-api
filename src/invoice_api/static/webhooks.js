// Addresses that are called when an invoice changes: register, try, switch back on, delete.

import { h, clear } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { dateTime } from "./format.js";
import { alertBox, check, confirmButton, field, infoBox, loading, named, show } from "./ui.js";

const EVENTS = ["invoice.created", "invoice.updated", "invoice.deleted"];

export function webhooksSection() {
  const list = h("div", null, loading());
  const created = h("div");
  const error = alertBox();
  const info = infoBox();
  const url = h("input", { id: "wh-url", type: "url", maxLength: 500, required: true, autocomplete: "off" });
  const password = h("input", { id: "wh-password", type: "password", autocomplete: "current-password", required: true, maxLength: 128 });
  const boxes = EVENTS.map((event) => h("input", { id: `wh-${event}`, type: "checkbox", value: event, checked: true }));

  // Runs an action, shows what went wrong, and reads the list again.
  async function attempt(action) {
    show(error, "");
    show(info, "");
    try {
      await action();
      await refresh();
    } catch (failure) {
      show(info, "");
      show(error, explain(failure));
    }
  }

  async function test(hook, button) {
    button.disabled = true;
    await attempt(async () => {
      show(info, text.webhooks.testing);
      const result = await request("POST", `/webhooks/${hook.id}/test`);
      show(info, result.delivered ? text.webhooks.testOk(result.status_code) : text.webhooks.testFailed(result.status_code ?? "—"));
    });
    button.disabled = false;
  }

  function item(hook) {
    const state = hook.disabled_at
      ? text.webhooks.disabled
      : hook.last_delivery_at
        ? text.webhooks.lastDelivery(dateTime(hook.last_delivery_at), hook.last_status_code ?? "—")
        : text.webhooks.never;
    const tryButton = h("button", { class: "btn ghost small", type: "button", onclick: () => test(hook, tryButton) }, text.webhooks.test);
    return h(
      "li",
      null,
      h("strong", { class: "mono break" }, hook.url),
      h("p", { class: "hint" }, hook.events.map((event) => named(text.webhooks.events, event)).join(" · "), " — ", state),
      h(
        "div",
        { class: "actions" },
        tryButton,
        hook.disabled_at
          ? h("button", { class: "btn ghost small", type: "button", onclick: () => attempt(() => request("POST", `/webhooks/${hook.id}/enable`)) }, text.webhooks.enable)
          : null,
        confirmButton({
          label: text.common.delete,
          confirmLabel: text.webhooks.deleteConfirm,
          onConfirm: () => attempt(() => request("DELETE", `/webhooks/${hook.id}`)),
        }),
      ),
    );
  }

  async function refresh() {
    const hooks = await request("GET", "/webhooks");
    clear(list).append(hooks.length === 0 ? h("p", { class: "muted" }, text.webhooks.empty) : h("ul", { class: "plain keys" }, hooks.map(item)));
  }

  async function onCreate(event) {
    event.preventDefault();
    const events = boxes.filter((box) => box.checked).map((box) => box.value);
    if (events.length === 0) {
      show(error, text.webhooks.pickEvent);
      return;
    }
    await attempt(async () => {
      const hook = await request("POST", "/webhooks", { json: { password: password.value, url: url.value.trim(), events } });
      url.value = "";
      password.value = "";
      clear(created).append(h("p", { class: "info" }, text.webhooks.secretOnce), h("p", { class: "mono secret" }, hook.secret));
    });
  }

  refresh().catch((failure) => {
    clear(list);
    show(error, explain(failure));
  });
  return h(
    "section",
    { class: "card block", "aria-labelledby": "wh-title" },
    h("h2", { id: "wh-title" }, text.webhooks.title),
    h("p", { class: "hint" }, text.webhooks.lead),
    h(
      "form",
      { onsubmit: onCreate },
      field(text.webhooks.url, url),
      h(
        "fieldset",
        { class: "choices" },
        h("legend", null, text.webhooks.when),
        boxes.map((box) => check(box, text.webhooks.events[box.value])),
      ),
      field(text.account.currentPassword, password),
      h("button", { class: "btn primary", type: "submit" }, text.webhooks.add),
    ),
    created,
    info,
    error,
    list,
  );
}
