// Draws the synthetic invoices of evals/scans.py as a scanner would leave them (a picture in a
// PDF, without text), for the evals. Only needed after changing one of them.
//   uv run python -m evals.scans > scans.json && node scripts/make_scans.mjs scans.json evals/scans
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch } from "./chrome.mjs";

const [source, folder] = process.argv.slice(2);
const scans = JSON.parse(readFileSync(source, "utf8"));
const WIDTH = 794, HEIGHT = 1123, SCALE = 1.4, QUALITY = 45; // A4 at 96 dpi, times the scale

const STYLE = `
  * { box-sizing: border-box; margin: 0 }
  html { background: #d9d8d4; overflow: hidden }
  .sheet { width: ${WIDTH}px; height: ${HEIGHT}px; padding: 64px 60px; background: #fbfaf6; color: #1b1b1f;
    font: 15px/1.5 Arial, sans-serif; filter: grayscale(1); transform-origin: center }
  h1 { font-size: 25px } h2 { font-size: 19px; margin: 18px 0 6px } p { margin: 5px 0 }
  table { width: 100%; border-collapse: collapse; margin: 22px 0 }
  th, td { padding: 7px 6px; border-bottom: 1px solid #999; text-align: right } th { font-size: 13px }
  th:first-child, td:first-child { text-align: left }
  .totals { width: 55%; margin-left: auto } .total td { font-weight: bold; font-size: 18px }
  .two { display: flex; justify-content: space-between; gap: 40px } .small { font-size: 11px; color: #444; margin-top: 40px }
  .typed { font-family: "Courier New", monospace }
  .dust { position: fixed; inset: 0; opacity: .16; mix-blend-mode: multiply; pointer-events: none }`;
const LOOKS = {
  clean: "transform: rotate(.3deg)",
  tilted: "transform: rotate(-1.4deg); filter: grayscale(1) contrast(.9)",
  faded: "transform: rotate(1.8deg); filter: grayscale(1) contrast(.5) brightness(1.12) blur(.5px)",
};
const DUST = `<svg class="dust" width="100%" height="100%"><filter id="n"><feTurbulence type="fractalNoise"
  baseFrequency=".7" numOctaves="2" seed="7"/><feColorMatrix type="saturate" values="0"/></filter>
  <rect width="100%" height="100%" filter="url(#n)"/></svg>`;

// One picture per page, and nothing else: there is no text for a reader to find.
function pdf(pictures, fingerprint) {
  const [w, h] = [Math.round(WIDTH * SCALE), Math.round(HEIGHT * SCALE)];
  const objects = [];
  const kids = pictures.map((_, i) => `${3 + i * 3} 0 R`).join(" ");
  objects.push(Buffer.from("<< /Type /Catalog /Pages 2 0 R >>"));
  objects.push(Buffer.from(`<< /Type /Pages /Kids [${kids}] /Count ${pictures.length} >>`));
  pictures.forEach((picture, i) => {
    const id = 3 + i * 3;
    const drawing = "q 595 0 0 842 0 0 cm /Im0 Do Q";
    objects.push(Buffer.from(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /XObject << /Im0 ${id + 2} 0 R >> >> /Contents ${id + 1} 0 R >>`));
    objects.push(Buffer.from(`<< /Length ${drawing.length} >>\nstream\n${drawing}\nendstream`));
    objects.push(Buffer.concat([
      Buffer.from(`<< /Type /XObject /Subtype /Image /Width ${w} /Height ${h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${picture.length} >>\nstream\n`),
      picture,
      Buffer.from("\nendstream"),
    ]));
  });
  const parts = [Buffer.from(`%PDF-1.4\n% source ${fingerprint}\n`)];
  const offsets = [];
  let length = parts[0].length;
  const add = (part) => { parts.push(part); length += part.length; };
  objects.forEach((body, i) => {
    offsets.push(length);
    add(Buffer.concat([Buffer.from(`${i + 1} 0 obj\n`), body, Buffer.from("\nendobj\n")]));
  });
  const xref = length;
  const rows = offsets.map((o) => `${String(o).padStart(10, "0")} 00000 n \n`).join("");
  add(Buffer.from(`xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${rows}trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`));
  return Buffer.concat(parts);
}

const chrome = await launch();
try {
  await chrome.send("Page.enable");
  await chrome.send("Emulation.setDeviceMetricsOverride", { width: WIDTH, height: HEIGHT, deviceScaleFactor: SCALE, mobile: false });
  const { frameTree } = (await chrome.send("Page.getFrameTree")).result;
  for (const { id, look, pages, fingerprint } of scans) {
    const pictures = [];
    for (const body of pages) {
      const html = `<!doctype html><meta charset="utf-8"><style>${STYLE}</style><div class="sheet" style="${LOOKS[look]}">${body}</div>${DUST}`;
      await chrome.send("Page.setDocumentContent", { frameId: frameTree.frame.id, html });
      const shot = await chrome.send("Page.captureScreenshot", { format: "jpeg", quality: QUALITY });
      pictures.push(Buffer.from(shot.result.data, "base64"));
    }
    const file = pdf(pictures, fingerprint);
    writeFileSync(join(folder, `${id}.pdf`), file);
    console.log(id, `${Math.round(file.length / 1024)} KB`);
  }
} finally {
  await chrome.close();
}
