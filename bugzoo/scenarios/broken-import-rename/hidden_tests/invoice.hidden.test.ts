import { expect, it } from "vitest";
import { renderInvoiceHeader } from "../src/app/invoice";

it("renders the invoice header", async () => {
  await expect(renderInvoiceHeader({ id: "INV-7", issuedAt: "2026-11-01T10:00:00Z", amountCents: 900 })).resolves.toBe(
    "Invoice INV-7 - 2026-11-01",
  );
});
