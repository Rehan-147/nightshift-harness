import { expect, it } from "vitest";
import { renderInvoiceHeader } from "../src/app/invoice";

it("reproduces: invoice header fails to load its date helper", async () => {
  await expect(renderInvoiceHeader({ id: "INV-1", issuedAt: "2026-01-02T00:00:00Z", amountCents: 1 })).resolves.toContain(
    "2026-01-02",
  );
});
