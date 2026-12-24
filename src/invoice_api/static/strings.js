// Every piece of text the page shows. The words live in strings-en.js and strings-es.js; this
// module picks one of them. `text` is a live binding: whoever imports it sees the language that
// is active at the moment it reads, and the page draws itself again when the language changes.

import { en } from "./strings-en.js";
import { es } from "./strings-es.js";

const TABLES = { en, es };
export const LANGUAGES = Object.keys(TABLES);
const STORAGE_KEY = "invoice-api.language";

function stored() {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage can be blocked: the page works, it just forgets the choice
  }
}

function initial() {
  const saved = stored();
  // hasOwn: a value from storage is never trusted to name a property.
  if (saved && Object.hasOwn(TABLES, saved)) return saved;
  return (navigator.language ?? "en").toLowerCase().startsWith("es") ? "es" : "en";
}

let language = initial();
export let text = TABLES[language];

export function currentLanguage() {
  return language;
}

export function setLanguage(code) {
  if (!Object.hasOwn(TABLES, code)) return;
  language = code;
  text = TABLES[code];
  try {
    localStorage.setItem(STORAGE_KEY, code);
  } catch {
    /* not remembered */
  }
}
