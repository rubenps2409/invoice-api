// Light, dark, or whatever the system says. The colours are pairs in styles.css (light-dark()),
// so choosing one only sets an attribute that fixes `color-scheme`.

import { h } from "./dom.js";
import { text } from "./strings.js";
import { readPref, writePref } from "./prefs.js";

const THEMES = ["system", "light", "dark"];

function current() {
  const saved = readPref("theme");
  return THEMES.includes(saved) ? saved : "system";
}

export function applyTheme(theme = current()) {
  if (theme === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}

export function themeSwitch() {
  const chosen = current();
  return h(
    "select",
    {
      class: "small-select",
      id: "theme",
      "aria-label": text.theme.label,
      onchange: (event) => {
        writePref("theme", event.target.value);
        applyTheme(event.target.value);
      },
    },
    THEMES.map((theme) => h("option", { value: theme, selected: theme === chosen }, text.theme[theme])),
  );
}
