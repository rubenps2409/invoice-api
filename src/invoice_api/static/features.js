// What this deployment allows (limits, whether email works), read once from the server. The
// defaults are the server's own, so the page works even if the request fails.

import { request } from "./api.js";

export const features = {
  email_enabled: false,
  require_email_verification: false,
  max_invoice_text_chars: 20_000,
  max_upload_bytes: 5 * 1024 * 1024,
  max_pdf_pages: 10,
  max_scanned_pdf_pages: 3,
  max_batch_items: 5,
  trash_retention_days: 30,
};

export async function loadFeatures() {
  try {
    Object.assign(features, await request("GET", "/features", { auth: false }));
  } catch {
    /* keep the defaults */
  }
}
