import type { Account } from "@/lib/types/entities";

export interface CoaTreeNode {
  account: Account;
  depth: number;
  hasChildren: boolean;
  childCount: number;
  subtreeCount: number;
}

const compareCode = (a: Account, b: Account): number =>
  (a.code ?? "").localeCompare(b.code ?? "", undefined, {
    numeric: true,
    sensitivity: "base",
  });

/**
 * Build an ordered hierarchical tree list for a single AccountType section.
 * When `searchQuery` is non-empty, matching nodes plus all of their ancestor
 * chain nodes are retained and `autoExpandIds` collects ancestors to open.
 */
export function buildCoaTree(
  typeRows: Account[],
  searchQuery = ""
): { nodes: CoaTreeNode[]; autoExpandIds: Set<string>; parentIds: Set<string> } {
  const byId = new Map<string, Account>(typeRows.map((r) => [r.id, r]));
  const childrenMap = new Map<string, Account[]>();

  for (const row of typeRows) {
    const pid = row.parent_account_id;
    if (pid && byId.has(pid) && pid !== row.id) {
      const list = childrenMap.get(pid) ?? [];
      list.push(row);
      childrenMap.set(pid, list);
    }
  }
  for (const list of childrenMap.values()) {
    list.sort(compareCode);
  }

  const parentIds = new Set<string>(childrenMap.keys());
  const roots = typeRows
    .filter((r) => !r.parent_account_id || !byId.has(r.parent_account_id))
    .sort(compareCode);

  const q = searchQuery.trim().toLowerCase();
  const visibleIds = new Set<string>();
  const autoExpandIds = new Set<string>();

  if (q) {
    for (const row of typeRows) {
      const hay = `${row.code} ${row.name} ${row.description ?? ""}`.toLowerCase();
      if (!hay.includes(q)) continue;
      visibleIds.add(row.id);
      // Include ancestor chain so matched leaves stay grounded in their hierarchy
      let pid = row.parent_account_id;
      const seen = new Set<string>([row.id]);
      while (pid && byId.has(pid) && !seen.has(pid)) {
        seen.add(pid);
        visibleIds.add(pid);
        autoExpandIds.add(pid);
        pid = byId.get(pid)?.parent_account_id ?? null;
      }
    }
  }

  const subtreeCountMap = new Map<string, number>();
  const countSubtree = (id: string, guard = new Set<string>()): number => {
    if (subtreeCountMap.has(id)) return subtreeCountMap.get(id)!;
    if (guard.has(id)) return 0;
    guard.add(id);
    const kids = (childrenMap.get(id) ?? []).filter(
      (k) => !q || visibleIds.has(k.id)
    );
    let total = kids.length;
    for (const k of kids) {
      total += countSubtree(k.id, guard);
    }
    subtreeCountMap.set(id, total);
    return total;
  };

  const nodes: CoaTreeNode[] = [];
  const visited = new Set<string>();

  const walk = (acct: Account, depth: number) => {
    if (visited.has(acct.id)) return;
    if (q && !visibleIds.has(acct.id)) return;
    visited.add(acct.id);

    const visibleKids = (childrenMap.get(acct.id) ?? []).filter(
      (k) => !q || visibleIds.has(k.id)
    );
    nodes.push({
      account: acct,
      depth,
      hasChildren: visibleKids.length > 0,
      childCount: visibleKids.length,
      subtreeCount: countSubtree(acct.id),
    });
    for (const child of visibleKids) {
      walk(child, depth + 1);
    }
  };

  for (const root of roots) {
    walk(root, 0);
  }
  return { nodes, autoExpandIds, parentIds };
}

/**
 * Filter flattened tree nodes according to which parent IDs are expanded.
 * A child is visible iff every ancestor in its current rendered chain is expanded.
 */
export function visibleCoaNodes(
  nodes: CoaTreeNode[],
  expandedIds: Set<string>
): CoaTreeNode[] {
  const out: CoaTreeNode[] = [];
  const collapsedAtDepth: number[] = [];

  for (const node of nodes) {
    while (
      collapsedAtDepth.length > 0 &&
      node.depth <= collapsedAtDepth[collapsedAtDepth.length - 1]
    ) {
      collapsedAtDepth.pop();
    }
    if (collapsedAtDepth.length > 0) continue;

    out.push(node);
    if (node.hasChildren && !expandedIds.has(node.account.id)) {
      collapsedAtDepth.push(node.depth);
    }
  }
  return out;
}

/**
 * Default initial expanded set: expand category headers (Current Assets,
 * Non-Current Assets, Product Sales, Revenue from Services, Current Liabilities,
 * Operating Expenses, etc.) while keeping party control ledgers (1100 AR, 2010 AP,
 * `is_control_account`) collapsed so 30+ customer/supplier sub-ledgers stay tidy.
 */
export function defaultExpandedIds(rows: Account[]): Set<string> {
  const childSet = new Set(rows.map((r) => r.parent_account_id).filter(Boolean));
  const expanded = new Set<string>();
  for (const r of rows) {
    if (!childSet.has(r.id)) continue;
    const isPartyControl =
      r.is_control_account ||
      r.code === "1100" ||
      r.code === "2010" ||
      /^accounts\s+(receivable|payable)$/i.test((r.name ?? "").trim());
    if (!isPartyControl) {
      expanded.add(r.id);
    }
  }
  return expanded;
}
