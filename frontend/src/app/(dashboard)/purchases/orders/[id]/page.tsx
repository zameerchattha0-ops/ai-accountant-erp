"use client";

import { useCallback } from "react";
import { useParams } from "next/navigation";
import { useOrg } from "@/lib/hooks/useOrg";
import { purchaseOrderGet } from "@/lib/api/client";
import DocShell from "@/components/print/DocShell";
import { buildPurchaseOrderDoc } from "@/components/print/build";
import type { PrintDoc } from "@/components/print/types";

/**
 * Enterprise printable & downloadable procurement document page.
 * Supports Request for Quotation (RFQ-#), Purchase Order (PO-#),
 * and Goods Received Note (GRN-#) at `/purchases/orders/[id]`.
 */
export default function PurchaseOrderPrintPage() {
  const params = useParams<{ id: string }>();
  const { org } = useOrg();

  const load = useCallback(async (): Promise<PrintDoc | null> => {
    const res = await purchaseOrderGet(params.id);
    const order = res?.order;
    if (!order) return null;
    return buildPurchaseOrderDoc(order, {
      orgName: org?.legal_name ?? org?.name ?? "Your Company",
      orgLogoUrl: org?.logo_url ?? null,
      orgTaxNumber: org?.tax_number ?? null,
      orgStrn: org?.strn ?? null,
      currencyCode: org?.base_currency_code ?? "PKR",
    });
  }, [params.id, org]);

  return (
    <DocShell
      backHref="/purchases/orders"
      backLabel="Back to procurement"
      load={load}
    />
  );
}
