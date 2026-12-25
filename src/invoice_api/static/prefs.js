// Choices that the browser remembers: theme, table columns, page size, shortcuts. Never a secret.
// Storage can be blocked, or hold anything: whoever reads a value checks it.

const PREFIX = "invoice-api.";

export function readPref(name) {
  try {
    return JSON.parse(localStorage.getItem(PREFIX + name));
  } catch {
    return null;
  }
}

export function writePref(name, value) {
  try {
    localStorage.setItem(PREFIX + name, JSON.stringify(value));
  } catch {
    /* not remembered */
  }
}
