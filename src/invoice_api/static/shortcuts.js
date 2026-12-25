// Keyboard shortcuts. Single letters get in the way of speech input and of some assistive
// tools, so they can be switched off (WCAG 2.1.4), and they never fire while typing.

import { h } from "./dom.js";
import { text } from "./strings.js";
import { openDialog } from "./dialog.js";
import { readPref, writePref } from "./prefs.js";
import { check } from "./ui.js";

const enabled = () => readPref("shortcuts") !== false;

function isTyping(target) {
  return target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
}

export function openShortcutsHelp(tabs) {
  const toggle = h("input", {
    id: "shortcuts-on",
    type: "checkbox",
    checked: enabled(),
    onchange: () => writePref("shortcuts", toggle.checked),
  });
  const line = (key, label) => [h("dt", null, h("kbd", null, key)), h("dd", null, label)];
  openDialog({
    title: text.shortcuts.title,
    content: [
      h(
        "dl",
        { class: "facts shortcuts" },
        tabs.map((tab, index) => line(String(index + 1), text.shell.tabs[tab])),
        line("/", text.shortcuts.search),
        line("?", text.shortcuts.help),
        line("Esc", text.shortcuts.close),
      ),
      check(toggle, text.shortcuts.enable),
    ],
  });
}

// `tabs` are the names in order; `go(tab)` shows one. Nothing happens unless `active()`.
export function installShortcuts({ tabs, go, active }) {
  document.addEventListener("keydown", (event) => {
    if (!enabled() || !active() || event.ctrlKey || event.metaKey || event.altKey) return;
    if (isTyping(event.target) || document.querySelector("dialog[open]")) return;
    const tab = tabs[Number(event.key) - 1];
    if (tab) {
      go(tab);
    } else if (event.key === "/") {
      const focusSearch = () => document.getElementById("f-q")?.focus();
      if (document.getElementById("f-q")) {
        focusSearch();
      } else {
        // The tab is drawn when the address changes, by a listener that is older than this one.
        window.addEventListener("hashchange", focusSearch, { once: true });
        go("invoices");
      }
    } else if (event.key === "?") {
      openShortcutsHelp(tabs);
    } else {
      return;
    }
    event.preventDefault();
  });
}
