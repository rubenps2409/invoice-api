// Every piece of text the page shows. The words live in one file per language (strings-*.js), and
// only the one in use is loaded. `text` is a live binding: whoever imports it sees the language
// that is active at the moment it reads, and the page draws itself again when it changes.

const TABLES = {
  en: async () => (await import("./strings-en.js")).en,
  es: async () => (await import("./strings-es.js")).es,
  pt: async () => (await import("./strings-pt.js")).pt,
  fr: async () => (await import("./strings-fr.js")).fr,
};
export const LANGUAGES = Object.keys(TABLES);
const DEFAULT = "en";
const STORAGE_KEY = "invoice-api.language";

function stored() {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage can be blocked: the page works, it just forgets the choice
  }
}

// The choice made before, or else the first language of the browser that there is a table for.
function initial() {
  const preferred = (navigator.languages ?? []).map((code) => code.toLowerCase().split("-")[0]);
  // hasOwn: a value from storage or from the browser is never trusted to name a property.
  return [stored(), ...preferred].find((code) => code && Object.hasOwn(TABLES, code)) ?? DEFAULT;
}

let language = initial();
export let text = await TABLES[language]();

export function currentLanguage() {
  return language;
}

export async function setLanguage(code) {
  if (!Object.hasOwn(TABLES, code)) return;
  text = await TABLES[code]();
  language = code;
  try {
    localStorage.setItem(STORAGE_KEY, code);
  } catch {
    /* not remembered */
  }
}
