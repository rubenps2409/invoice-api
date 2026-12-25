import { currentLanguage } from "./strings.js";

// Display helpers. The API sends money as decimal strings ("1210.00"); these only format
// them for the eye, nothing is calculated here.

export function money(amount, currency) {
  try {
    return new Intl.NumberFormat(currentLanguage(), {
      style: "currency",
      currency,
      currencyDisplay: "code",
    })
      .format(amount)
      .replace(/ /g, " ");
  } catch {
    return `${amount} ${currency}`;
  }
}

// A model call costs fractions of a cent, so keep the significant decimals: 0.00034 -> $0.00034.
export function usd(amount) {
  const value = Number(amount);
  if (!Number.isFinite(value) || value === 0) return "$0.00";
  const fixed = value.toFixed(5).replace(/0+$/, "");
  const [whole, decimals = ""] = fixed.split(".");
  return `$${whole}.${decimals.padEnd(2, "0")}`;
}

export function isoDate(iso) {
  if (!iso) return "";
  const date = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(currentLanguage(), { dateStyle: "medium", timeZone: "UTC" }).format(date);
}

// Withholding is subtracted from the total, so it is shown with the opposite sign.
export function negate(amount) {
  const value = String(amount);
  if (Number(value) === 0) return value;
  return value.startsWith("-") ? value.slice(1) : `-${value}`;
}

export function isZero(amount) {
  return Number(amount) === 0;
}

export function waitText(seconds) {
  const s = Math.max(1, Math.ceil(seconds));
  if (s < 60) return `${s} s`;
  const minutes = Math.ceil(s / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

export function dateTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso ?? "";
  return new Intl.DateTimeFormat(currentLanguage(), { dateStyle: "medium", timeStyle: "short" }).format(date);
}

// "8.875" -> "8.875%", written as each language does.
export function percent(rate) {
  return new Intl.NumberFormat(currentLanguage(), { style: "percent", maximumFractionDigits: 3 }).format(Number(rate) / 100);
}

export function integer(value) {
  return Number(value).toLocaleString(currentLanguage());
}

// "2026-03" -> "Mar 2026" (the month of an issue date, as the summary groups them).
export function monthLabel(yearMonth, { short = false } = {}) {
  const date = new Date(`${yearMonth}-01T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return yearMonth;
  return new Intl.DateTimeFormat(currentLanguage(), { month: "short", year: short ? "2-digit" : "numeric", timeZone: "UTC" }).format(date);
}

// A figure on a chart axis: in full up to 10 000, compact on an axis that goes past it.
export function tick(value, highest) {
  const notation = Math.abs(highest) >= 10_000 ? "compact" : "standard";
  return new Intl.NumberFormat(currentLanguage(), { notation, maximumFractionDigits: 1 }).format(value);
}

export function fileSize(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
