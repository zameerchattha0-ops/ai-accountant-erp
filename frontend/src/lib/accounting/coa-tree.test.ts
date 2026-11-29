import { describe, expect, it } from "vitest";
import type { Account } from "@/lib/types/entities";
import { buildCoaTree, defaultExpandedIds, visibleCoaNodes } from "./coa-tree";

const mk = (
  id: string,
  code: string,
  name: string,
  parent_account_id: string | null = null,
  extra: Partial<Account> = {}
): Account => ({
  id,
  organization_id: "org-1",
  code,
  name,
  account_type: extra.account_type ?? "ASSET",
  normal_balance: extra.normal_balance ?? "DEBIT",
  parent_account_id,
  is_control_account: false,
  is_system: false,
  is_active: true,
  description: null,
  ...extra,
});

describe("coa-tree", () => {
  it("orders roots before children and respects numeric hierarchical sub-codes", () => {
    const rows = [
      mk("c10", "1100-0010", "Zeta Corp", "ar"),
      mk("c2", "1100-0002", "Beta Ltd", "ar"),
      mk("ar", "1100", "Accounts Receivable", "ca", { is_control_account: true }),
      mk("ca", "1000", "Current Assets", null),
      mk("ppe1", "1510-001", "Computer Equipment", "ppe"),
      mk("ppe", "1510", "Property, Plant & Equipment", "nca"),
      mk("nca", "1500", "Non-Current Assets", null),
    ];

    const { nodes } = buildCoaTree(rows);
    expect(nodes.map((n) => [n.account.code, n.depth])).toEqual([
      ["1000", 0],
      ["1100", 1],
      ["1100-0002", 2],
      ["1100-0010", 2],
      ["1500", 0],
      ["1510", 1],
      ["1510-001", 2],
    ]);

    const defaults = defaultExpandedIds(rows);
    // Current Assets, Non-Current Assets, PPE expanded; AR control account collapsed
    expect(defaults.has("ca")).toBe(true);
    expect(defaults.has("nca")).toBe(true);
    expect(defaults.has("ppe")).toBe(true);
    expect(defaults.has("ar")).toBe(false);

    const visible = visibleCoaNodes(nodes, defaults);
    expect(visible.map((v) => v.account.code)).toEqual([
      "1000",
      "1100",
      "1500",
      "1510",
      "1510-001",
    ]);
  });

  it("keeps ancestor paths and auto-expands matching branches during search", () => {
    const rows = [
      mk("p", "4000", "Product Sales", null, { account_type: "REVENUE", normal_balance: "CREDIT" }),
      mk("p1", "4000-001", "chairs Sales", "p", { account_type: "REVENUE", normal_balance: "CREDIT" }),
      mk("s", "4001", "Revenue from Services", null, { account_type: "REVENUE", normal_balance: "CREDIT" }),
      mk("s1", "4001-001", "Consulting Revenue", "s", { account_type: "REVENUE", normal_balance: "CREDIT" }),
    ];

    const { nodes, autoExpandIds } = buildCoaTree(rows, "consulting");
    expect(nodes.map((n) => n.account.code)).toEqual(["4001", "4001-001"]);
    expect(autoExpandIds.has("s")).toBe(true);
    expect(autoExpandIds.has("p")).toBe(false);
  });
});
