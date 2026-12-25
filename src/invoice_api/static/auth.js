import { h } from "./dom.js";
import { request, explain, session } from "./api.js";
import { text } from "./strings.js";
import { features } from "./features.js";
import { alertBox, infoBox, show } from "./ui.js";
import { EXAMPLE } from "./samples.js";
import { slip } from "./slip.js";

function wordmark() {
  return h("p", { class: "wordmark" }, text.brand, h("span", null, text.brandSuffix));
}

function card(...children) {
  return h(
    "main",
    { class: "auth", id: "main" },
    h("section", { class: "card auth-card", "aria-labelledby": "auth-title" }, wordmark(), ...children),
  );
}

// What the service does, shown instead of told: the text of an invoice and what comes out of it.
function example() {
  return h(
    "aside",
    { class: "example", "aria-label": text.auth.example },
    h("p", { class: "hint" }, text.auth.example),
    h("div", { class: "source" }, h("p", { class: "eyebrow" }, text.auth.examplePaste), h("pre", { lang: "es" }, EXAMPLE.source)),
    slip(EXAMPLE.invoice, { heading: text.auth.exampleResult, supplier: EXAMPLE.supplier }, h("p", { class: "checked" }, text.extract.checked)),
  );
}

// The sign-in / create-account screen. `onSignedIn` runs once a token is stored.
export function authView({ message, onSignedIn, onForgot, languageSwitch }) {
  let mode = "signin";

  const error = alertBox();
  const info = infoBox(message);
  const email = h("input", {
    id: "email",
    type: "email",
    name: "email",
    required: true,
    autocomplete: "email",
    maxLength: 255,
    spellcheck: false,
  });
  const password = h("input", {
    id: "password",
    type: "password",
    name: "password",
    required: true,
    minLength: 8,
    maxLength: 128,
    autocomplete: "current-password",
  });
  const hint = h("p", { class: "hint", id: "password-hint", hidden: true }, text.auth.passwordHint);
  // Shown only when the API says the account has a second factor.
  const otp = h("input", {
    id: "otp",
    name: "otp",
    autocomplete: "one-time-code",
    maxLength: 20,
    spellcheck: false,
  });
  const otpField = h("div", { class: "field", hidden: true }, h("label", { for: "otp" }, text.auth.otp), otp);
  const submit = h("button", { class: "btn primary block", type: "submit" }, text.auth.signIn);
  const forgot = h(
    "button",
    { class: "link", type: "button", hidden: !features.email_enabled, onclick: () => onForgot(email.value.trim()) },
    text.auth.forgot,
  );

  const tabs = {
    signin: h(
      "button",
      { type: "button", class: "seg", "aria-pressed": "true", onclick: () => setMode("signin") },
      text.auth.signInTab,
    ),
    register: h(
      "button",
      { type: "button", class: "seg", "aria-pressed": "false", onclick: () => setMode("register") },
      text.auth.registerTab,
    ),
  };

  function setMode(next) {
    mode = next;
    tabs.signin.setAttribute("aria-pressed", String(mode === "signin"));
    tabs.register.setAttribute("aria-pressed", String(mode === "register"));
    submit.textContent = mode === "signin" ? text.auth.signIn : text.auth.register;
    password.autocomplete = mode === "signin" ? "current-password" : "new-password";
    hint.hidden = mode === "signin";
    forgot.hidden = mode !== "signin" || !features.email_enabled;
    otpField.hidden = true;
    otp.value = "";
    error.hidden = true;
    info.hidden = true;
  }

  function setBusy(busy) {
    submit.disabled = busy;
    email.disabled = busy;
    password.disabled = busy;
    otp.disabled = busy;
    if (busy) submit.textContent = text.auth.working;
    else submit.textContent = mode === "signin" ? text.auth.signIn : text.auth.register;
  }

  async function onSubmit(event) {
    event.preventDefault();
    show(error, "");
    info.hidden = true;
    const credentials = { email: email.value.trim(), password: password.value };
    setBusy(true);
    try {
      if (mode === "register") {
        await request("POST", "/auth/register", { json: credentials, auth: false });
      }
      const form = { username: credentials.email, password: credentials.password };
      if (!otpField.hidden) form.otp = otp.value.trim();
      const token = await request("POST", "/auth/login", { form, auth: false });
      session.save(token.access_token);
      onSignedIn(token);
    } catch (failure) {
      setBusy(false);
      if (mode === "signin" && failure?.code === "second_factor_required") {
        otpField.hidden = false;
        info.textContent = text.auth.otpAsk;
        info.hidden = false;
        otp.focus();
        return;
      }
      if (mode === "signin" && failure?.code === "second_factor_invalid") {
        show(error, text.auth.otpInvalid);
        otp.focus();
        return;
      }
      show(error, explain(failure));
      password.focus();
    }
  }

  return h(
    "main",
    { class: "auth auth-split", id: "main" },
    h(
      "section",
      { class: "card auth-card", "aria-labelledby": "auth-title" },
      h("div", { class: "auth-top" }, wordmark(), languageSwitch),
      h("h1", { id: "auth-title" }, text.auth.intro),
      h("div", { class: "segmented", role: "group", "aria-label": text.auth.account }, tabs.signin, tabs.register),
      info,
      h(
        "form",
        { onsubmit: onSubmit, novalidate: false },
        h("label", { for: "email" }, text.auth.email),
        email,
        h("label", { for: "password" }, text.auth.password),
        password,
        hint,
        otpField,
        error,
        submit,
        forgot,
      ),
      h("p", { class: "fine" }, text.auth.demoNote),
      h("p", { class: "fine" }, text.auth.privacyNote),
    ),
    example(),
  );
}

// "Forgot my password": asks for the email and says the same whatever the answer.
export function forgotView({ email: initial, onBack }) {
  const error = alertBox();
  const info = infoBox();
  const email = h("input", { id: "email", type: "email", required: true, autocomplete: "email", maxLength: 255, value: initial ?? "" });
  const submit = h("button", { class: "btn primary block", type: "submit" }, text.auth.sendLink);

  async function onSubmit(event) {
    event.preventDefault();
    show(error, "");
    submit.disabled = true;
    try {
      await request("POST", "/auth/forgot-password", { json: { email: email.value.trim() }, auth: false });
      show(info, text.auth.linkSent);
    } catch (failure) {
      show(error, explain(failure));
      submit.disabled = false;
    }
  }

  return card(
    h("h1", { id: "auth-title" }, text.auth.forgotTitle),
    h("p", { class: "lead" }, text.auth.forgotLead),
    h("form", { onsubmit: onSubmit }, h("label", { for: "email" }, text.auth.email), email, info, error, submit),
    h("button", { class: "link", type: "button", onclick: onBack }, text.auth.backToSignIn),
  );
}

// The page of the link in the reset email: a new password, once.
export function resetView({ token, onDone, onBack }) {
  const error = alertBox();
  const password = h("input", { id: "password", type: "password", required: true, minLength: 8, maxLength: 128, autocomplete: "new-password" });
  const submit = h("button", { class: "btn primary block", type: "submit" }, text.auth.setPassword);

  async function onSubmit(event) {
    event.preventDefault();
    show(error, "");
    submit.disabled = true;
    try {
      await request("POST", "/auth/reset-password", { json: { token, new_password: password.value }, auth: false });
      onDone();
    } catch (failure) {
      show(error, failure?.status === 422 ? `${text.auth.linkInvalid} ${failure.detail}` : explain(failure));
      submit.disabled = false;
    }
  }

  return card(
    h("h1", { id: "auth-title" }, text.auth.resetTitle),
    h(
      "form",
      { onsubmit: onSubmit },
      h("label", { for: "password" }, text.auth.newPassword),
      password,
      h("p", { class: "hint" }, text.auth.passwordHint),
      error,
      submit,
    ),
    h("button", { class: "link", type: "button", onclick: onBack }, text.auth.backToSignIn),
  );
}

// The page of the link in the verification email: confirms the address on arrival.
export function verifyView({ token, onDone }) {
  const body = h("p", { class: "muted", role: "status" }, text.auth.verifying);
  request("POST", "/auth/verify-email", { json: { token }, auth: false })
    .then(() => {
      body.textContent = text.auth.verified;
    })
    .catch(() => {
      body.textContent = text.auth.linkInvalid;
      body.className = "alert";
    });
  return card(
    h("h1", { id: "auth-title" }, text.auth.verifyTitle),
    body,
    h("button", { class: "btn primary block", type: "button", onclick: onDone }, text.auth.continue),
  );
}
