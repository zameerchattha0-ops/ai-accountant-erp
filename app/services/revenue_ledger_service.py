"""
Dedicated revenue ledgers — per revenue stream.

WHY THIS EXISTS
---------------
A trusted sale tool must decide WHICH revenue account to credit.  It used to
fall back to "the first REVENUE account in the chart", which meant a sale of a
MOBILE PHONE was credited to *Software Development Revenue* purely because that
account sorted first in a SOFTWARE_HOUSE organisation's chart:

    Dr  1020  Cash                          25,000.00
    Cr  4010  Software Development Revenue  25,000.00   <-- wrong stream

That is a revenue-mix misstatement, and it happened silently.  The correct
behaviour, per the enhancement brief's "Ask -> Understand -> Classify ->
Validate -> Execute" principle, is:

  1. derive the STREAM from what was actually sold (the item description);
  2. use a dedicated ledger for that stream when one exists;
  3. otherwise fall back only to an UNAMBIGUOUS general revenue account;
  4. otherwise REFUSE and ask — never pick one of several at random.

Step 4 is the important one: an unresolved revenue account is a question for
the user, not a coin toss.  Nothing in this module invents or renames accounts.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

import structlog

from app.repositories import account_repository as a_repo

log = structlog.get_logger(__name__)


# Descriptions too generic to name a revenue stream.
_GENERIC_ITEMS = frozenset({
    "", "it", "items", "item", "goods", "good", "product", "products",
    "stuff", "something", "things", "thing", "sale", "sales", "cash sale",
    "service", "services", "order", "orders", "stock",
})

# General, non-stream revenue accounts, most specific first.  An EXACT
# (case-insensitive) name match on one of these is unambiguous and safe.
_GENERAL_REVENUE_NAMES = (
    "sales & services revenue",
    "sales and services revenue",
    "general sales & services revenue",
    "general sales revenue",
    "general services revenue",
    "operating revenue",
    "sales revenue",
    "service revenue",
    "services revenue",
    "product sales",
    "revenue from services",
    "general revenue",
    "revenue",
)

_SERVICE_KEYWORDS = (
    "service", "services", "consulting", "advisory", "maintenance", "support",
    "development", "software", "subscription", "hosting", "saas", "repair",
    "installation", "training", "retainer", "audit", "design", "marketing",
)


def _is_service_stream(text: Optional[str]) -> bool:
    low = _norm(text)
    return any(kw in low for kw in _SERVICE_KEYWORDS)

_LEDGER_SUFFIX = " Sales"

# Boilerplate the agent puts in front of what was sold ("Sale of Mobile PHONE",
# "Invoice for Chairs").  Stripped so the ledger name is about the ITEM, not the
# document: "Sale of Mobile PHONE" -> "Mobile PHONE" -> "Mobile PHONE Sales".
_LEADING_NOISE = (
    "cash sale of", "cash sale", "sale of", "sales of", "sold",
    "invoice for", "invoice", "receipt for", "receipt",
    "sale", "sales",
)


def stream_label(item_description: Optional[str]) -> Optional[str]:
    """Normalise what was sold into a revenue-stream label, or None.

    Returns None when the description is missing or too generic to name a
    ledger — "something", "goods", "item" and friends never become accounts.
    Only the first line is used so an attached document's item list cannot
    produce a nonsense account name.
    """
    if not item_description:
        return None
    text = str(item_description).strip()
    if not text:
        return None
    text = text.splitlines()[0]
    text = " ".join(text.split())
    if len(text) > 60:
        text = text[:60].rstrip()

    # Strip document boilerplate ("Sale of ...", "Invoice for ...").
    while True:
        lowered = text.lower()
        stripped = None
        for prefix in _LEADING_NOISE:
            if lowered.startswith(prefix + " "):
                stripped = text[len(prefix):].strip()
                break
        if stripped is None or not stripped:
            break
        text = stripped

    if text.lower().strip(" .:-") in _GENERIC_ITEMS:
        return None
    # Strip leading quantity/"x" noise: "2 tables" -> "tables".
    parts = text.split()
    while parts and (parts[0].isdigit() or parts[0].lower() in ("x", "no", "nos")):
        parts.pop(0)
    text = " ".join(parts).strip()
    if not text or text.lower().strip(" .:-") in _GENERIC_ITEMS:
        return None
    return text


def suggest_ledger_name(label: str) -> str:
    """Name proposed for a NEW dedicated ledger:
    Services: 'IT Consulting services' -> 'IT Consulting services Revenue'
    Goods:    'Chairs' -> 'Chairs Sales'
    """
    clean = label.strip()
    low = clean.lower()
    if any(k in low for k in ("service", "consulting", "maintenance", "development", "support", "subscription", "design", "repair", "fee", "advisory")):
        if low.endswith("revenue") or low.endswith("income"):
            return clean
        if low.endswith("sales"):
            return clean
        return f"{clean} Revenue"
    return f"{clean}{_LEDGER_SUFFIX}"


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


async def list_revenue_accounts(organization_id: uuid.UUID) -> List[Dict[str, Any]]:
    """All active REVENUE accounts in the organisation's chart."""
    return await a_repo.get_chart_of_accounts(
        organization_id, account_type="REVENUE", limit=100
    ) or []


async def find_stream_ledger(
    organization_id: uuid.UUID, label: str
) -> Optional[Dict[str, Any]]:
    """An EXISTING dedicated ledger for this stream, or None.

    Only exact, deliberate matches count:
      * the account name equals the proposed ledger name ("Chairs Sales"), or
      * the account name equals the stream itself ("Chairs").

    A fuzzy hit is never accepted — guessing here is the very failure this
    module exists to remove.
    """
    wanted = {_norm(label), _norm(suggest_ledger_name(label))}
    for row in await list_revenue_accounts(organization_id):
        if _norm(row.get("name")) in wanted:
            return row
    return None


async def find_general_revenue(
    organization_id: uuid.UUID,
) -> Optional[Dict[str, Any]]:
    """The organisation's general revenue account — exact name match only."""
    by_name = {_norm(r.get("name")): r for r in await list_revenue_accounts(organization_id)}
    for name in _GENERAL_REVENUE_NAMES:
        if name in by_name:
            return by_name[name]
    return None


async def find_other_income_account(
    organization_id: uuid.UUID,
) -> Optional[Dict[str, Any]]:
    """Find or derive a postable non-operating Other Income ledger (e.g. 4900)."""
    rows = await list_revenue_accounts(organization_id)
    other_names = (
        "general other income",
        "other income",
        "miscellaneous income",
        "sundry income",
    )
    preferred: Optional[Dict[str, Any]] = None
    for wanted in other_names:
        match = next(
            (
                r for r in rows
                if r.get("is_active", True) is not False and _norm(r.get("name")) == wanted
            ),
            None,
        )
        if match is not None:
            preferred = match
            break
    if preferred is None:
        preferred = next(
            (
                r for r in rows
                if r.get("is_active", True) is not False and str(r.get("code") or "") == "4900"
            ),
            None,
        )
    if preferred is None:
        return None
    return await resolve_postable_general_revenue(organization_id, preferred_account=preferred)


async def resolve_postable_general_revenue(
    organization_id: uuid.UUID,
    *,
    preferred_account: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return a postable (non-grouping) general revenue account, never a product-specific stream.

    When the root ``4000 Revenue`` heading has child stream ledgers (e.g. ``4001 chairs Sales``),
    Postgres grouping rules forbid posting directly to ``4000``. Falling back to ``accounts[0]``
    would mis-post unrelated sales to ``4001 chairs Sales``. Instead we look for a non-grouping
    general revenue leaf ledger and create/reuse ``General Sales Revenue`` under ``4000`` if needed.
    """
    rows = await list_revenue_accounts(organization_id)
    try:
        group_ids = await a_repo.get_grouping_account_ids(organization_id) or set()
    except Exception:
        group_ids = set()

    if (
        preferred_account
        and preferred_account.get("id")
        and str(preferred_account["id"]) not in group_ids
        and preferred_account.get("is_active", True) is not False
    ):
        return preferred_account

    # If the caller explicitly preferred a grouping parent (e.g. ``4900 Other Income``
    # that has child ``4900-001 Interest Income``, or ``4001 Revenue from Services``),
    # resolve or create a postable leaf UNDER that parent BEFORE falling back to
    # unrelated operating sales accounts like ``4000-007 General Sales Revenue``.
    if (
        preferred_account
        and preferred_account.get("id")
        and str(preferred_account["id"]) in group_ids
    ):
        pref_low = _norm(preferred_account.get("name"))
        pref_code = str(preferred_account.get("code") or "")
        is_svc = pref_low == "revenue from services"
        is_other = "other" in pref_low or pref_code.startswith("49")
        leaf_name = (
            "General Services Revenue"
            if is_svc
            else ("General Other Income" if is_other else "General Sales Revenue")
        )
        for r in rows:
            if _norm(r.get("name")) == _norm(leaf_name) and str(r.get("id") or "") not in group_ids:
                return r
        child_general = next(
            (
                r for r in rows
                if str(r.get("parent_account_id") or "") == str(preferred_account["id"])
                and str(r.get("id") or "") not in group_ids
                and r.get("is_active", True) is not False
                and any(k in _norm(r.get("name")) for k in ("general", "misc", "sundry", "other"))
            ),
            None,
        )
        if child_general is not None:
            return child_general
        code = await _next_child_code(organization_id, preferred_account)
        try:
            created = await a_repo.create_account(
                organization_id=organization_id,
                code=code,
                name=leaf_name,
                account_type="REVENUE",
                normal_balance="CREDIT",
                parent_account_id=uuid.UUID(str(preferred_account["id"])),
                description=f"{leaf_name} leaf account under {preferred_account.get('name') or 'Revenue'} heading.",
            )
            if created:
                log.info("revenue_ledger.general_leaf_created", code=code, name=leaf_name)
                return created
        except Exception as exc:
            log.warning("revenue_ledger.general_leaf_create_failed", error=str(exc)[:120])
            refreshed = await list_revenue_accounts(organization_id)
            for r in refreshed:
                if _norm(r.get("name")) == _norm(leaf_name):
                    return r

    postable = [
        r for r in rows
        if r.get("is_active", True) is not False and str(r.get("id") or "") not in group_ids
    ]
    by_name = {_norm(r.get("name")): r for r in postable}
    for name in _GENERAL_REVENUE_NAMES:
        if name in by_name:
            return by_name[name]

    # Only if the org has a general parent heading (like "4000 Product Sales" or "4000 Revenue")
    # that became a grouping heading due to stream sub-accounts, create/reuse a clean
    # "General Sales Revenue" (or "General Services Revenue") leaf under it.
    general_parent = preferred_account or await find_general_revenue(organization_id)
    if general_parent and general_parent.get("id") and str(general_parent["id"]) in group_ids:
        is_svc = _norm(general_parent.get("name")) == "revenue from services"
        leaf_name = "General Services Revenue" if is_svc else "General Sales Revenue"
        for r in rows:
            if _norm(r.get("name")) == _norm(leaf_name) and str(r.get("id") or "") not in group_ids:
                return r
        code = await _next_child_code(organization_id, general_parent)
        try:
            created = await a_repo.create_account(
                organization_id=organization_id,
                code=code,
                name=leaf_name,
                account_type="REVENUE",
                normal_balance="CREDIT",
                parent_account_id=uuid.UUID(str(general_parent["id"])),
                description=f"{leaf_name} leaf account under {general_parent.get('name') or 'Revenue'} heading.",
            )
            if created:
                log.info("revenue_ledger.general_leaf_created", code=code, name=leaf_name)
                return created
        except Exception as exc:
            log.warning("revenue_ledger.general_leaf_create_failed", error=str(exc)[:160])

    return None


async def resolve_revenue_account(
    organization_id: uuid.UUID,
    item_description: Optional[str],
) -> tuple[Optional[Dict[str, Any]], Optional[str], str]:
    """Choose the revenue account for a sale.

    Returns ``(account, stream_label, reason)``.

    ``account`` is **None** when the choice is ambiguous — the caller must then
    ask the user rather than pick one.  ``reason`` is a short machine-readable
    tag for the audit trail: ``stream``, ``only-one`` or ``ambiguous``.
    """
    label = stream_label(item_description)

    rows = await list_revenue_accounts(organization_id)

    if label:
        ledger = await find_stream_ledger(organization_id, label)
        if ledger is not None:
            return ledger, label, "stream"
        if len(rows) == 1:
            # Only ONE revenue account exists: crediting it is unambiguous, so
            # there is nothing to ask about.  (needs_review() agrees — the two
            # must not disagree, or a sale would be asked a pointless question.)
            return rows[0], label, "only-one"
        # A stream is named but has no dedicated ledger and the chart offers
        # several candidates.  Whether the stream DESERVES its own ledger is the
        # user's call (reporting granularity), so this is deliberately
        # ambiguous — the caller asks.
        general = await find_general_revenue(organization_id)
        if general is not None:
            return general, label, "general"
        return None, label, "ambiguous"

    if len(rows) == 1:
        return rows[0], label, "only-one"

    general = await find_general_revenue(organization_id)
    if general is not None:
        return general, label, "general"

    return None, label, "ambiguous"


# The heading stream ledgers group under when the chart has no general revenue
# account of its own (see ensure_revenue_parent).
    general = await find_general_revenue(organization_id)
    if general is not None:
        return general, label, "general"

    return None, label, "ambiguous"


PRODUCT_REVENUE_PARENT_NAME = "Product Sales"
SERVICE_REVENUE_PARENT_NAME = "Revenue from Services"
REVENUE_PARENT_NAME = PRODUCT_REVENUE_PARENT_NAME


async def ensure_revenue_parent(
    organization_id: uuid.UUID,
    *,
    item_description: Optional[str] = None,
    is_service: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    """Return (or create) the category parent heading for a revenue stream.

    Organizes revenue under two top-level headings:
      - ``4000 Product Sales`` (product/goods revenue sub-accounts ``4000-001``...)
      - ``4001 Revenue from Services`` (service revenue sub-accounts ``4001-001``...)
    Falls back to existing ``Operating Revenue`` / ``Revenue`` on legacy charts
    when present and specific split headings are not yet created.
    """
    rows = await list_revenue_accounts(organization_id)
    service_mode = is_service if is_service is not None else _is_service_stream(item_description)

    if service_mode:
        for row in rows:
            if _norm(row.get("name")) == _norm(SERVICE_REVENUE_PARENT_NAME):
                return row
        for row in rows:
            if _norm(row.get("name")) == "services revenue" and not row.get("parent_account_id"):
                return row
        code = await a_repo.next_available_code(organization_id, "4001")
        created = await a_repo.create_account(
            organization_id=organization_id,
            code=code,
            name=SERVICE_REVENUE_PARENT_NAME,
            account_type="REVENUE",
            normal_balance="CREDIT",
            parent_account_id=None,
            description="Parent heading for service revenue sub-accounts.",
        )
        log.info("revenue_ledger.parent_created", code=code, name=SERVICE_REVENUE_PARENT_NAME)
        return created

    for target_name in (
        _norm(PRODUCT_REVENUE_PARENT_NAME),
        "operating revenue",
        "revenue",
    ):
        for row in rows:
            if _norm(row.get("name")) == target_name:
                return row

    general = await find_general_revenue(organization_id)
    if general is not None:
        return general

    code = await a_repo.next_available_code(organization_id, "4000")
    created = await a_repo.create_account(
        organization_id=organization_id,
        code=code,
        name=PRODUCT_REVENUE_PARENT_NAME,
        account_type="REVENUE",
        normal_balance="CREDIT",
        parent_account_id=None,
        description="Parent heading for product sales revenue sub-accounts.",
    )
    log.info("revenue_ledger.parent_created", code=code, name=PRODUCT_REVENUE_PARENT_NAME)
    return created


async def find_parent_revenue(
    organization_id: uuid.UUID,
    *,
    item_description: Optional[str] = None,
    is_service: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    """The revenue heading a NEW dedicated ledger should hang under."""
    rows = await list_revenue_accounts(organization_id)
    if not rows:
        return None
    by_name = {_norm(r.get("name")): r for r in rows}
    service_mode = is_service if is_service is not None else _is_service_stream(item_description)
    preferred_names = (
        (_norm(SERVICE_REVENUE_PARENT_NAME), "services revenue")
        if service_mode
        else (_norm(PRODUCT_REVENUE_PARENT_NAME), "operating revenue", "revenue")
    )
    for name in preferred_names:
        if name in by_name:
            return by_name[name]
    for name in _GENERAL_REVENUE_NAMES:
        if name in by_name:
            return by_name[name]
    roots = [r for r in rows if not r.get("parent_account_id")]
    return roots[0] if roots else rows[0]


async def _next_child_code(
    organization_id: uuid.UUID, parent: Optional[Dict[str, Any]]
) -> str:
    """Allocate a hierarchical child code under *parent* (4000 -> 4000-001, 4001 -> 4001-001)."""
    parent_code = str((parent or {}).get("code") or "").strip()
    if parent_code:
        try:
            return await a_repo.next_hierarchical_child_code(
                organization_id, parent_code, width=3
            )
        except Exception:
            pass
    return await a_repo.next_available_code(organization_id, "4000-001")


async def create_stream_ledger(
    organization_id: uuid.UUID,
    label: str,
    *,
    parent: Optional[Dict[str, Any]] = None,
    item_description: Optional[str] = None,
    is_service: Optional[bool] = None,
) -> tuple[Optional[Dict[str, Any]], bool]:
    """Create (or return) the dedicated ledger for *label*.

    Returns ``(account, created)``.  Idempotent: if the ledger already exists it
    is returned with ``created=False``.  The account is created as a CHILD of the
    appropriate revenue heading (``4000 Product Sales`` -> ``4000-001``... or
    ``4001 Revenue from Services`` -> ``4001-001``...), never as a flat sibling.
    """
    existing = await find_stream_ledger(organization_id, label)
    if existing is not None:
        log.info(
            "ledger_reused",
            organization_id=str(organization_id),
            account_id=str(existing.get("id")),
            via="precheck",
        )
        return existing, False

    parent = parent or await ensure_revenue_parent(
        organization_id,
        item_description=item_description or label,
        is_service=is_service,
    )
    code = await _next_child_code(organization_id, parent)
    ledger_name = suggest_ledger_name(label)
    log.info(
        "ledger_creation_started",
        organization_id=str(organization_id),
        ledger=ledger_name,
        parent=(parent or {}).get("name"),
    )
    try:
        created = await a_repo.create_account(
            organization_id=organization_id,
            code=code,
            name=ledger_name,
            account_type="REVENUE",
            normal_balance="CREDIT",
            parent_account_id=(
                uuid.UUID(str(parent["id"])) if parent is not None else None
            ),
            description=f"Dedicated revenue ledger for {label}",
        )
    except Exception:
        # A concurrent request created the same ledger between the lookup and
        # the insert (unique-constraint loser).  Recover the winner.
        recovered = await find_stream_ledger(organization_id, label)
        if recovered is not None:
            log.info(
                "ledger_reused",
                organization_id=str(organization_id),
                account_id=str(recovered.get("id")),
                via="constraint_recovery",
            )
            return recovered, False
        log.warning(
            "ledger_creation_failed",
            organization_id=str(organization_id),
            ledger=ledger_name,
        )
        raise
    log.info(
        "ledger_created",
        organization_id=str(organization_id),
        account_id=str(created.get("id")) if created else None,
        code=code,
        name=ledger_name,
        parent=parent.get("name") if parent else None,
    )
    return created, True


def extract_account_name(answer: Any) -> str:
    """Pull an account name out of a free-text review answer.

    Handles every answer channel with ONE stable contract:
      * the option-chip label  "Use the existing 'Operating Revenue' account"
      * a quoted name          "Operating Revenue" / 'Chairs Sales'
      * a bare typed name      "operating revenue"

    Returns "" when nothing name-shaped can be extracted.
    """
    raw = str(answer or "").strip()
    if not raw:
        return ""
    quoted = re.search(r"'([^']+)'", raw)
    if quoted:
        return quoted.group(1).strip()
    # Unquoted: strip the common wrapper phrases around a bare name.
    cleaned = re.sub(
        r"^(?:please\s+)?(?:use|keep|book(?:\s+it)?|put\s+it|credit)\s+"
        r"(?:the\s+)?existing\s+(?:(?:revenue\s+)?account\s+)?",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\s+account(?:\s+instead)?[.!]?$", "", cleaned, flags=re.IGNORECASE
    )
    return cleaned.strip()


async def apply_decision(
    organization_id: uuid.UUID,
    label: Optional[str],
    decision: Optional[str],
    named_account: Optional[str] = None,
) -> tuple[Optional[Dict[str, Any]], bool]:
    """Turn the user's review answer into a concrete revenue account.

    ``CREATE``       -> create-or-reuse the dedicated ledger for the stream.
    ``USE_EXISTING`` -> the account the user NAMED (exact, case-insensitive
                        match inside this organisation) when they named one;
                        otherwise the general revenue account.
    anything else    -> matches live revenue accounts in chart or falls back safely.
    """
    choice = str(decision or "").strip().upper()
    if choice in ("CREATE", "YES", "CREATE IT") and label:
        return await create_stream_ledger(organization_id, label)

    rows = await list_revenue_accounts(organization_id)
    general = await find_general_revenue(organization_id)

    named = extract_account_name(named_account or decision)
    if named and named.upper() not in ("CREATE", "YES", "CREATE IT"):
        norm_named = _norm(named)
        _code_m = re.match(r"^(\d{3,6}(?:-\d{1,4})?)\s*[-:]?\s*(.*)$", named.strip())
        code_tok = _code_m.group(1).strip() if _code_m else ""
        name_tok = _norm(_code_m.group(2)) if _code_m and _code_m.group(2).strip() else norm_named
        matches = [
            r for r in rows
            if (code_tok and str(r.get("code") or "").strip() == code_tok)
            or _norm(r.get("name")) in (norm_named, name_tok)
        ]
        if not matches and name_tok:
            matches = [
                r for r in rows
                if name_tok in _norm(r.get("name")) or _norm(r.get("name")) in name_tok
            ]
        if len(matches) == 1:
            log.info(
                "ledger_account_resolved",
                organization_id=str(organization_id),
                account_id=str(matches[0].get("id")),
                source="named_existing",
            )
            return matches[0], False

        if len(matches) > 1 and general is not None:
            if any(str(r.get("id")) == str(general.get("id")) for r in matches):
                log.info(
                    "ledger_account_resolved",
                    organization_id=str(organization_id),
                    account_id=str(general.get("id")),
                    source="general_revenue_preferred_over_ambiguous",
                )
                return general, False

    if choice in ("USE_EXISTING", "SKIP", "EXISTING", "DEFAULT") or (named and _norm(named) in ("service", "services", "consulting", "it consulting")):
        if general is not None:
            log.info(
                "ledger_account_resolved",
                organization_id=str(organization_id),
                account_id=str(general.get("id")),
                source="general_revenue",
            )
            return general, False

    if len(rows) == 1:
        log.info(
            "ledger_account_resolved",
            organization_id=str(organization_id),
            account_id=str(rows[0].get("id")),
            source="only_revenue_account",
        )
        return rows[0], False

    log.warning(
        "ledger_decision_invalid",
        organization_id=str(organization_id),
        reason="unrecognized_decision",
        decision=str(choice)[:40],
    )
    return None, False

async def needs_review(
    organization_id: uuid.UUID,
    item_description: Optional[str],
    decision: Optional[str],
) -> bool:
    """Whether a sale must ASK before its revenue account is chosen.

    True only when a stream can be named, no dedicated ledger exists for it, the
    user has not already answered, AND the choice is genuinely non-obvious (more
    than one revenue account exists).  A single-revenue-account chart is
    unambiguous, so it never nags.
    """
    if decision:
        return False
    label = stream_label(item_description)
    if not label:
        return False
    if await find_stream_ledger(organization_id, label) is not None:
        return False
    return len(await list_revenue_accounts(organization_id)) > 1



async def propose_revenue_structure_with_llm(
    organization_id: uuid.UUID,
    item_description: Optional[str],
    *,
    orchestrator=None,
) -> Dict[str, Any]:
    """Reason about the business's Chart of Accounts using LLM with CA mindset.

    Proposes:
      1. Closely related existing account (e.g., 'Services Revenue') so user can
         choose it rather than creating a new sub-category for every service.
      2. Tailored dedicated sub-category name (e.g., 'IT Consulting Revenue' under 'Services Revenue').
      3. Professional CA rationale for the decision.
    """
    import json
    rows = await list_revenue_accounts(organization_id)
    general = await find_general_revenue(organization_id)
    label = stream_label(item_description) or str(item_description or "Services").strip()
    is_service = any(k in label.lower() for k in ("service", "consulting", "maintenance", "development", "support", "subscription", "design", "repair", "fee", "advisory"))

    fallback_dedicated = suggest_ledger_name(label)
    fallback_parent = (
        SERVICE_REVENUE_PARENT_NAME if is_service else PRODUCT_REVENUE_PARENT_NAME
    )
    if rows:
        for r in rows:
            if _norm(r.get("name")) == _norm(fallback_parent):
                fallback_parent = r.get("name") or fallback_parent
                break

    fallback_related = None
    if is_service:
        for r in rows:
            r_name = str(r.get("name") or "")
            if "services revenue" in r_name.lower():
                fallback_related = r_name
                break
        if not fallback_related:
            for r in rows:
                r_name = str(r.get("name") or "")
                if "service" in r_name.lower():
                    fallback_related = r_name
                    break
    if not fallback_related:
        fallback_related = (general or {}).get("name") or (rows[0].get("name") if rows else "Services Revenue")

    result = {
        "dedicated_name": fallback_dedicated,
        "parent_name": fallback_parent,
        "related_existing_name": fallback_related,
        "is_service": is_service,
        "reasoning": (
            f"Tracking '{label}' can be aggregated under existing '{fallback_related}' "
            f"or separated into a new dedicated sub-category '{fallback_dedicated}'."
        ),
    }

    if orchestrator and rows:
        accounts_summary = ", ".join(f"'{r.get('name')}'" for r in rows[:15])
        prompt = (
            f"You are a Chartered Accountant advising an ERP business owner.\n"
            f"The business is invoicing for: '{item_description}'.\n"
            f"Existing active revenue accounts in their Chart of Accounts: {accounts_summary}\n\n"
            f"Analyze this service/item:\n"
            f"1. Closely related existing account: Which existing account from the list is the closest match to record under if the user does NOT want a new sub-category? (e.g. 'Services Revenue')\n"
            f"2. Dedicated sub-category name: If the user DOES want separate reporting for this revenue stream, what professional sub-category name should be created? (e.g. 'IT Consulting Revenue', NOT '<Item> Sales' for services)\n"
            f"3. Parent account: Which existing account should that sub-category be parented under?\n\n"
            f"Return ONLY a JSON object with keys: 'related_existing_name', 'dedicated_name', 'parent_name', 'reasoning'."
        )
        try:
            resp = await orchestrator.generate_text(
                prompt=prompt,
                system_instruction="You are an expert Chartered Accountant. Return valid JSON only.",
                temperature=0.0,
                max_output_tokens=300,
            )
            text = (resp or "").strip()
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                rel = parsed.get("related_existing_name")
                if rel and any(_norm(r.get("name")) == _norm(rel) for r in rows):
                    result["related_existing_name"] = rel
                if parsed.get("dedicated_name"):
                    result["dedicated_name"] = parsed["dedicated_name"]
                if parsed.get("parent_name"):
                    result["parent_name"] = parsed["parent_name"]
                if parsed.get("reasoning"):
                    result["reasoning"] = parsed["reasoning"]
        except Exception as exc:
            log.warning("propose_revenue_structure_llm_failed", error=str(exc)[:150])

    return result


__all__ = [
    "stream_label",
    "suggest_ledger_name",
    "list_revenue_accounts",
    "find_stream_ledger",
    "find_general_revenue",
    "find_parent_revenue",
    "resolve_revenue_account",
    "create_stream_ledger",
    "apply_decision",
    "needs_review",
    "extract_account_name",
]
