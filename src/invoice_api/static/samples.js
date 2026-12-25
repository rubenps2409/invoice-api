// Synthetic invoices for the "use a sample" button and for the sign-in screen. Real companies and
// people are never used.

export const SAMPLES = [
  "FACTURA\nNº: F-2026-0042\nFecha: 15/10/2026\n\nEmisor: Estudio Lumbre Digital S.L.\nCIF: B12345678\nCalle Ejemplo 12, 28000 Madrid\n\nCliente: Taller Demo S.L.\nCIF: B87654321\n\nDescripción: Diseño y maquetación de sitio web\nBase imponible: 1.000,00 EUR\nIVA 21%: 210,00 EUR\nTOTAL: 1.210,00 EUR\n\nForma de pago: transferencia a 30 días.",
  "FACTURA Nº 2026/17\nFecha de emisión: 03/11/2026\n\nProfesional: Marina Vela Ejemplo\nNIF: 12345678Z\n\nCliente: Agencia Demo S.L.\n\nHonorarios por traducción técnica ........ 800,00 EUR\nIVA (21%) ................................ 168,00 EUR\nRetención IRPF (15%) ..................... -120,00 EUR\n\nTOTAL A PAGAR: 848,00 EUR",
  "INVOICE\nInvoice number: INV-3381\nDate: March 3, 2026\n\nFrom: Northwind Example LLC\nTax ID: 98-7654321\n\nBill to: Contoso Demo Inc.\n\nConsulting, 12 hours @ 150.00 USD ... 1,800.00 USD\nSales tax (8%) ....................... 144.00 USD\n\nTotal due: 1,944.00 USD",
];

// What the sign-in screen shows: a sample and the data that comes out of it. A test checks that
// it passes the same rules as an answer of the model.
export const EXAMPLE = {
  source: SAMPLES[1],
  supplier: { name: "Marina Vela Ejemplo", tax_id: "12345678Z" },
  invoice: {
    number: "2026/17",
    issue_date: "2026-11-03",
    base_amount: "800.00",
    tax_amount: "168.00",
    tax_lines: [{ rate: "21", base_amount: "800.00", tax_amount: "168.00" }],
    withholding_amount: "120.00",
    total_amount: "848.00",
    currency: "EUR",
    status: "pending",
    needs_review: false,
  },
};
