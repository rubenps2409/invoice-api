import { h, clear } from "./dom.js";
import { request, explain, download } from "./api.js";
import { text } from "./strings.js";
import { dateTime, integer } from "./format.js";
import { features } from "./features.js";
import { confirmButton, field, alertBox, infoBox, show } from "./ui.js";
import { securitySections } from "./security.js";

function profile(ctx) {
  const user = ctx.user;
  const info = infoBox();
  const error = alertBox();
  const resend = h("button", { class: "btn ghost small", type: "button", onclick: onResend }, text.account.resend);

  async function onResend() {
    show(error, "");
    resend.disabled = true;
    try {
      await request("POST", "/auth/resend-verification");
      show(info, text.account.resent);
    } catch (failure) {
      show(error, explain(failure));
      resend.disabled = false;
    }
  }

  return h(
    "section",
    { class: "card block", "aria-labelledby": "profile-title" },
    h("h2", { id: "profile-title" }, text.account.profile),
    h(
      "dl",
      { class: "facts" },
      h("dt", null, text.auth.email),
      h("dd", null, user.email),
      h("dt", null, text.account.emailStatus),
      h(
        "dd",
        null,
        user.email_verified ? text.account.verified : text.account.unverified,
        !user.email_verified && features.email_enabled ? [" ", resend] : null,
      ),
      user.created_at ? [h("dt", null, text.account.memberSince), h("dd", null, dateTime(user.created_at))] : [],
    ),
    info,
    error,
  );
}

function quality() {
  const body = h("div", { class: "quality" }, h("p", { class: "muted" }, text.invoices.loading));

  request("GET", "/usage/quality")
    .then((q) => {
      clear(body);
      if (q.extracted_invoices === 0) {
        body.append(h("p", { class: "muted" }, text.account.noExtractions));
        return;
      }
      const stat = (label, value) => h("div", { class: "stat" }, h("dt", null, label), h("dd", { class: "mono" }, value));
      body.append(
        h(
          "dl",
          { class: "stats" },
          stat(text.account.extracted, integer(q.extracted_invoices)),
          stat(text.account.pendingReview, integer(q.pending_review)),
          stat(text.account.confirmed, integer(q.confirmed_without_changes)),
          stat(text.account.corrected, integer(q.corrected_invoices)),
          stat(text.account.latency, q.average_latency_ms === null ? "—" : `${integer(q.average_latency_ms)} ms`),
        ),
      );
      const fields = Object.entries(q.corrections_by_field);
      if (fields.length > 0) {
        body.append(
          h("h3", null, text.account.correctedFields),
          h(
            "ul",
            { class: "plain" },
            fields.map(([name, count]) =>
              h("li", null, Object.hasOwn(text.account.fieldNames, name) ? text.account.fieldNames[name] : name, ": ", integer(count)),
            ),
          ),
        );
      }
    })
    .catch((failure) => clear(body).append(h("p", { class: "alert", role: "alert" }, explain(failure))));

  return h(
    "section",
    { class: "card block", "aria-labelledby": "quality-title" },
    h("h2", { id: "quality-title" }, text.account.quality),
    h("p", { class: "hint" }, text.account.qualityLead),
    body,
  );
}

function passwordForm(ctx) {
  const info = infoBox();
  const error = alertBox();
  const current = h("input", { id: "pw-current", type: "password", autocomplete: "current-password", required: true, maxLength: 128 });
  const next = h("input", { id: "pw-new", type: "password", autocomplete: "new-password", required: true, minLength: 8, maxLength: 128 });
  const submit = h("button", { class: "btn primary", type: "submit" }, text.account.changePassword);

  async function onSubmit(event) {
    event.preventDefault();
    show(info, "");
    show(error, "");
    submit.disabled = true;
    try {
      const token = await request("POST", "/auth/change-password", {
        json: { current_password: current.value, new_password: next.value },
      });
      // The other sessions ended; this one gets a token of the new version.
      ctx.tokenRenewed(token);
      current.value = "";
      next.value = "";
      show(info, text.account.passwordChanged);
    } catch (failure) {
      show(error, explain(failure, { action: "password" }));
    } finally {
      submit.disabled = false;
    }
  }

  return h(
    "section",
    { class: "card block", "aria-labelledby": "password-title" },
    h("h2", { id: "password-title" }, text.account.passwordTitle),
    h(
      "form",
      { onsubmit: onSubmit },
      field(text.account.currentPassword, current, { id: "pw-current" }),
      field(text.account.newPassword, next, { id: "pw-new", hint: text.auth.passwordHint }),
      info,
      error,
      submit,
    ),
    h("p", { class: "hint" }, text.account.passwordEndsOthers),
  );
}

function dataSection(ctx) {
  const error = alertBox();
  const password = h("input", { id: "del-password", type: "password", autocomplete: "current-password", maxLength: 128 });

  async function onExport() {
    show(error, "");
    try {
      await download("/users/me/export", { filename: "invoice-api-data.json" });
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  async function onLogoutAll() {
    try {
      await request("POST", "/auth/logout");
    } catch {
      /* the token may be gone already: the result is the same */
    }
    ctx.signOut(text.account.loggedOutEverywhere);
  }

  async function onDelete() {
    show(error, "");
    if (!password.value) {
      show(error, text.account.deleteNeedsPassword);
      password.focus();
      return;
    }
    try {
      await request("DELETE", "/users/me", { json: { password: password.value } });
      ctx.signOut(text.account.deleted);
    } catch (failure) {
      show(error, explain(failure, { action: "password" }));
    }
  }

  return h(
    "section",
    { class: "card block", "aria-labelledby": "data-title" },
    h("h2", { id: "data-title" }, text.account.dataTitle),
    h("p", { class: "hint" }, text.account.exportLead),
    h("div", { class: "actions" }, h("button", { class: "btn ghost", type: "button", onclick: onExport }, text.account.exportData)),
    h("h3", null, text.account.sessionsTitle),
    h("div", { class: "actions" }, h("button", { class: "btn ghost", type: "button", onclick: onLogoutAll }, text.account.logoutEverywhere)),
    h("h3", { class: "danger-title" }, text.account.deleteTitle),
    h("p", { class: "hint" }, text.account.deleteLead),
    field(text.account.currentPassword, password, { id: "del-password" }),
    error,
    confirmButton({
      label: text.account.deleteAccount,
      confirmLabel: text.account.deleteConfirm,
      onConfirm: onDelete,
      className: "btn danger",
    }),
  );
}

export function accountView(ctx) {
  return h(
    "section",
    { class: "panel", "aria-labelledby": "account-title" },
    h("h1", { id: "account-title" }, text.account.title),
    profile(ctx),
    quality(),
    passwordForm(ctx),
    ...securitySections(),
    dataSection(ctx),
  );
}

