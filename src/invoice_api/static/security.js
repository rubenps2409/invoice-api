import { h, clear } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { dateTime } from "./format.js";
import { webhooksSection } from "./webhooks.js";
import { alertBox, confirmButton, field, fillWith, infoBox, loading, named, show } from "./ui.js";

// The second factor: turn it on with an authenticator app, keep the recovery codes, turn it off.
function twoFactor(ctx) {
  const body = h("div", null, loading());
  const error = alertBox();
  const info = infoBox();

  async function refresh() {
    show(error, "");
    try {
      const status = await request("GET", "/auth/2fa");
      clear(body).append(status.enabled ? enabledView(status) : disabledView());
    } catch (failure) {
      clear(body);
      show(error, explain(failure));
    }
  }

  function codesView(codes) {
    return h(
      "div",
      { class: "recovery" },
      h("p", { class: "hint" }, text.security.recoveryLead),
      h("ul", { class: "plain mono" }, codes.map((code) => h("li", null, code))),
    );
  }

  function disabledView() {
    const box = h("div");
    const start = h("button", { class: "btn ghost", type: "button", onclick: onStart }, text.security.enable);

    async function onStart() {
      show(error, "");
      start.disabled = true;
      try {
        const setup = await request("POST", "/auth/2fa/setup");
        const code = h("input", {
          id: "tf-code",
          inputMode: "numeric",
          autocomplete: "one-time-code",
          maxLength: 6,
          required: true,
          pattern: "[0-9]{6}",
        });
        const password = h("input", { id: "tf-new-password", type: "password", autocomplete: "current-password", required: true, maxLength: 128 });
        const form = h(
          "form",
          { onsubmit: onConfirm },
          h("p", { class: "hint" }, text.security.setupLead),
          h("p", { class: "mono secret" }, setup.secret),
          field(text.security.code, code),
          field(text.account.currentPassword, password),
          h("button", { class: "btn primary", type: "submit" }, text.security.confirm),
        );
        async function onConfirm(event) {
          event.preventDefault();
          show(error, "");
          try {
            const done = await request("POST", "/auth/2fa/enable", { json: { password: password.value, code: code.value.trim() } });
            ctx.tokenRenewed(done); // the other sessions ended, and so did the old token of this one
            clear(body).append(h("p", { class: "info" }, text.security.enabled), codesView(done.recovery_codes));
          } catch (failure) {
            show(error, failure?.status === 422 ? text.security.wrongPasswordOrCode : explain(failure));
          }
        }
        clear(box).append(form);
        code.focus();
      } catch (failure) {
        show(error, explain(failure));
        start.disabled = false;
      }
    }

    return h("div", null, h("p", { class: "hint" }, text.security.lead), box, start);
  }

  function enabledView(status) {
    const password = h("input", { id: "tf-password", type: "password", autocomplete: "current-password", maxLength: 128 });
    const code = h("input", { id: "tf-off-code", autocomplete: "one-time-code", maxLength: 20 });

    async function onDisable() {
      show(error, "");
      show(info, "");
      try {
        await request("POST", "/auth/2fa/disable", { json: { password: password.value, code: code.value.trim() } });
        await refresh();
        show(info, text.security.disabled);
      } catch (failure) {
        show(error, failure?.status === 422 ? text.security.wrongPasswordOrCode : explain(failure));
      }
    }

    async function onNewCodes() {
      show(error, "");
      try {
        const fresh = await request("POST", "/auth/2fa/recovery-codes", { json: { password: password.value, code: code.value.trim() } });
        clear(codesBox).append(codesView(fresh.recovery_codes));
      } catch (failure) {
        show(error, failure?.status === 422 ? text.security.wrongPasswordOrCode : explain(failure));
      }
    }

    const codesBox = h("div");
    return h(
      "div",
      null,
      h("p", { class: "info" }, text.security.isOn(status.recovery_codes_left)),
      field(text.account.currentPassword, password),
      field(text.security.codeOrRecovery, code),
      h(
        "div",
        { class: "actions" },
        h("button", { class: "btn ghost", type: "button", onclick: onNewCodes }, text.security.newCodes),
        confirmButton({
          label: text.security.disable,
          confirmLabel: text.security.disableConfirm,
          onConfirm: onDisable,
          className: "btn danger",
        }),
      ),
      codesBox,
    );
  }

  refresh();
  return h(
    "section",
    { class: "card block", "aria-labelledby": "tf-title" },
    h("h2", { id: "tf-title" }, text.security.twoFactorTitle),
    info,
    error,
    body,
  );
}

function keyState(key) {
  if (key.revoked_at) return text.security.revokedOn(dateTime(key.revoked_at));
  if (key.expires_at && new Date(key.expires_at) <= new Date()) return text.security.expiredOn(dateTime(key.expires_at));
  const used = key.last_used_at ? text.security.lastUsed(dateTime(key.last_used_at)) : text.security.neverUsed;
  return key.expires_at ? `${used} · ${text.security.expiresOn(dateTime(key.expires_at))}` : used;
}

// Keys for scripts: shown once, read-only or full, revocable.
function apiKeys() {
  const list = h("div");
  const error = alertBox();
  const created = h("div");
  const name = h("input", { id: "key-name", maxLength: 100, required: true });
  const scope = h(
    "select",
    { id: "key-scope" },
    h("option", { value: "read" }, text.security.scopeRead),
    h("option", { value: "full" }, text.security.scopeFull),
  );
  const life = h(
    "select",
    { id: "key-life" },
    Object.entries(text.security.keyLives).map(([days, label]) => h("option", { value: days }, label)),
  );
  life.value = "90";
  const password = h("input", { id: "key-password", type: "password", autocomplete: "current-password", required: true, maxLength: 128 });

  async function refresh() {
    try {
      const keys = await request("GET", "/api-keys");
      clear(list);
      if (keys.length === 0) {
        list.append(h("p", { class: "muted" }, text.security.noKeys));
        return;
      }
      list.append(
        h(
          "ul",
          { class: "plain keys" },
          keys.map((key) =>
            h(
              "li",
              { class: "key-row" },
              h(
                "div",
                null,
                h("strong", null, key.name),
                " ",
                h("span", { class: "mono" }, `${key.prefix}…`),
                h("p", { class: "hint" }, named(text.security.scopes, key.scope), " · ", keyState(key)),
              ),
              key.revoked_at
                ? null
                : confirmButton({
                    label: text.security.revoke,
                    confirmLabel: text.security.revokeConfirm,
                    onConfirm: () => onRevoke(key.id),
                  }),
            ),
          ),
        ),
      );
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  async function onRevoke(id) {
    show(error, "");
    try {
      await request("DELETE", `/api-keys/${encodeURIComponent(id)}`);
      await refresh();
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  async function onCreate(event) {
    event.preventDefault();
    show(error, "");
    try {
      const key = await request("POST", "/api-keys", {
        json: {
          password: password.value,
          name: name.value.trim(),
          scope: scope.value,
          expires_in_days: life.value === "never" ? null : Number(life.value),
        },
      });
      name.value = "";
      password.value = "";
      clear(created).append(
        h("p", { class: "info" }, text.security.keyShownOnce),
        h("p", { class: "mono secret" }, key.key),
      );
      await refresh();
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  refresh();
  return h(
    "section",
    { class: "card block", "aria-labelledby": "keys-title" },
    h("h2", { id: "keys-title" }, text.security.keysTitle),
    h("p", { class: "hint" }, text.security.keysLead),
    h(
      "form",
      { onsubmit: onCreate },
      field(text.security.keyName, name),
      field(text.security.keyScope, scope),
      field(text.security.keyLife, life),
      field(text.account.currentPassword, password),
      h("button", { class: "btn ghost", type: "submit" }, text.security.createKey),
    ),
    created,
    error,
    list,
  );
}

async function recentEvents() {
  const events = await request("GET", "/users/me/audit");
  if (events.length === 0) return h("p", { class: "muted" }, text.security.noActivity);
  return h(
    "ul",
    { class: "plain events" },
    events
      .slice(0, 20)
      .map((event) =>
        h(
          "li",
          null,
          h("span", { class: "muted" }, dateTime(event.created_at)),
          h("span", null, named(text.security.events, event.event), event.detail ? ` (${event.detail})` : ""),
        ),
      ),
  );
}

// What happened to the account that is worth a look.
function activity() {
  const body = h("div");
  fillWith(body, recentEvents);
  return h(
    "section",
    { class: "card block", "aria-labelledby": "activity-title" },
    h("h2", { id: "activity-title" }, text.security.activityTitle),
    body,
  );
}

export function securitySections(ctx) {
  return [twoFactor(ctx), apiKeys(), webhooksSection(), activity()];
}
