"""

ERP AI Agent — Tool Registry

===============================

Maps the 36 registered ``ai.tools`` slugs to actual Python implementations.



Each tool handler receives ``(organization_id, **kwargs)`` and returns a

``ToolResult``.  Tools that are read-only are marked ``read_only=True``.

"""



from __future__ import annotations



import ast
import inspect
import textwrap
import uuid

from typing import Any, Callable, Coroutine, Dict, List, Optional, Type



from pydantic import BaseModel, Field

import structlog



from app.repositories import account_repository as account_repo

from app.models.schemas import ToolResult

from app.services import (

    customer_service,

    supplier_service,

    invoice_service,

    purchase_service,

    expense_service,

    payment_service,

    project_service,

    accounting_service,

    reporting_service,

    quotation_service,

    credit_note_service,

    purchase_return_service,

    bank_service,

    product_service,

    fixed_asset_service,

    service_service,

    employee_service,

    payroll_service,

    inventory_service,

    loan_service,

    tax_service,

)

from datetime import date



from app.accounting_engine import (

    auto_journal,

    ensure_cash_account,

    record_compound_journal,

    prepare_cogs_for_items,

    record_cash_purchase,

    record_cash_sale,

)

from app.tool_contract import contract_from_callable



log = structlog.get_logger(__name__)



# Type alias for a tool handler

ToolHandler = Callable[..., Coroutine[Any, Any, ToolResult]]



# Registry: slug -> (handler, read_only, description)

_TOOL_REGISTRY: Dict[str, Dict[str, Any]] = {}





def register(

    slug: str,

    *,

    handler: ToolHandler,

    read_only: bool = False,

    description: str = "",

    contract: Optional[Dict[str, Any]] = None,

    live_target: Optional[Callable[..., Any]] = None,

    args_model: Optional[Type[BaseModel]] = None,

):

    """Register a tool handler.



    ``contract`` is the tool's ARGUMENT contract, derived from the Python

    callable that consumes the arguments (``contract_from_callable``).  It is

    what lets Python reject an un-bindable call BEFORE the user is asked to

    approve it.  A tool that declares no contract is simply not validated.

    """

    if args_model is not None:

        setattr(handler, "_args_model", args_model)

    _TOOL_REGISTRY[slug] = {

        "handler": handler,

        "read_only": read_only,

        "description": description,

        "contract": contract,

        "live_target": live_target,

        "args_model": args_model,

    }





_TOOL_ALIASES: Dict[str, str] = {
    # Journal compound
    "record_compound_journal": "create_compound_journal",
    "compound_journal": "create_compound_journal",
        # Inventory / Stock status lookups
    "get_inventory": "get_inventory_status",
    "check_stock": "get_inventory_status",
    "view_inventory": "get_inventory_status",
    "fetch_inventory": "get_inventory_status",
    "list_inventory": "get_inventory_status",
    "inventory_status": "get_inventory_status",
    "check_inventory": "get_inventory_status",
    "stock_status": "get_inventory_status",
    "get_stock": "get_inventory_status",
    "get_stock_status": "get_inventory_status",
    "view_stock": "get_inventory_status",
    # Products & Services
    "search_products": "search_product",
    "list_products": "search_product",
    "get_products": "search_product",
    "find_product": "search_product",
    "search_services": "search_service",
    "list_services": "search_service",
    "get_services": "search_service",
    "find_service": "search_service",
    # Chart of Accounts
    "get_accounts": "get_chart_of_accounts",
    "list_accounts": "get_chart_of_accounts",
    "chart_of_accounts": "get_chart_of_accounts",
    "fetch_chart_of_accounts": "get_chart_of_accounts",
    "search_accounts": "search_account",
    "find_account": "search_account",
    # Customers & Suppliers
    "search_customers": "search_customer",
    "find_customer": "search_customer",
    "search_suppliers": "search_supplier",
    "find_supplier": "search_supplier",
    # Assets
    "search_assets": "search_fixed_asset",
    "search_fixed_assets": "search_fixed_asset",
    "get_fixed_assets": "search_fixed_asset",
    "list_fixed_assets": "search_fixed_asset",
    # Employees
    "search_employees": "search_employee",
    "find_employee": "search_employee",
    # Banks
    "get_bank_accounts": "list_bank_accounts",
    "search_bank_accounts": "list_bank_accounts",
}


def resolve_tool_alias(slug: str) -> str:
    """Map a tool alias or synonym to its canonical registered slug."""
    if slug in _TOOL_ALIASES:
        return _TOOL_ALIASES[slug]
    if slug in _TOOL_REGISTRY:
        return slug

    # Intelligent normalization: handle LLM underscore/hyphen variations (e.g. createpurchaseorder -> create_purchase_order)
    clean = slug.replace("_", "").replace("-", "").lower()
    for reg_slug in _TOOL_REGISTRY:
        if reg_slug.replace("_", "").replace("-", "").lower() == clean:
            return reg_slug

    for alias_slug, target in _TOOL_ALIASES.items():
        if alias_slug.replace("_", "").replace("-", "").lower() == clean:
            return target

    return slug


def get_handler(slug: str) -> Dict[str, Any] | None:
    """Return the registered entry for *slug*, resolving aliases if needed."""
    canonical = resolve_tool_alias(slug)
    return _TOOL_REGISTRY.get(canonical)





def list_tools() -> list[str]:

    """Return all registered tool slugs."""

    return list(_TOOL_REGISTRY.keys())





def tool_contracts() -> Dict[str, Dict[str, Any]]:

    """Every DECLARED argument contract, keyed by tool slug.



    Used by the reasoning layer to validate a proposed plan against the

    callables that will execute it (see app/tool_contract.py).  Tools without a

    declared contract are absent — never validated, never assumed strict.

    """

    return {

        slug: entry["contract"]

        for slug, entry in _TOOL_REGISTRY.items()

        if entry.get("contract")

    }


def _infer_param_schema(pname: str, *, is_uuid: bool = False, annotation: Any = None) -> Dict[str, Any]:
    """Infer a JSON-Schema property definition from parameter name & type hint."""
    ann_str = str(annotation or "").lower()
    low = pname.lower()
    if "bool" in ann_str or low.startswith(("is_", "only_", "out_of_", "apply_", "deduct_", "withholding_tax")):
        if low in ("withholding_tax_rate",):
            return {"type": "number", "description": f"Numeric parameter {pname}"}
        return {"type": "boolean", "description": f"Boolean flag {pname}"}
    if "int" in ann_str and "float" not in ann_str:
        return {"type": "integer", "description": f"Integer parameter {pname}"}
    if "float" in ann_str or "decimal" in ann_str or low in (
        "amount", "unit_price", "cost_price", "sales_price", "price", "quantity",
        "total", "subtotal", "tax_amount", "tax_rate_percent", "sales_tax_rate",
        "wht_amount", "wht_rate", "wht_rate_percent", "withholding_tax_rate",
        "discount_total", "tax_total", "credit_limit", "basic_salary", "salary",
        "salvage_value", "absences", "days_absent", "interest_rate",
    ):
        return {"type": "number", "description": f"Numeric parameter {pname}"}
    if "list" in ann_str or "sequence" in ann_str or low in (
        "items", "lines", "reference_numbers", "allowances", "employee_absences",
    ):
        if low in ("items", "lines"):
            return {
                "type": "array",
                "description": f"Line items list ({pname})",
                "items": {
                    "type": "object",
                    "properties": {
                        "description": {"type": "string", "description": "Line item description"},
                        "quantity": {"type": "number", "description": "Quantity (>0)"},
                        "unit_price": {"type": "number", "description": "Unit price"},
                    },
                },
            }
        return {"type": "array", "description": f"List parameter {pname}", "items": {"type": "string"}}
    if "dict" in ann_str or "mapping" in ann_str:
        return {"type": "object", "description": f"Structured object {pname}"}
    if is_uuid or low.endswith("_id"):
        return {"type": "string", "description": f"UUID for {pname}"}
    return {"type": "string", "description": f"Parameter {pname}"}


def _resolve_live_target(target: Any) -> Optional[Callable[..., Any]]:
    if callable(target):
        return target
    if isinstance(target, str) and ":" in target:
        mod_name, attr_name = target.split(":", 1)
        try:
            import importlib
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, attr_name, None)
            if callable(fn):
                return fn
        except Exception:
            return None
    return None


def derive_live_parameter_schema(slug: str) -> Dict[str, Any]:
    """Derive live parameter properties & required fields directly from Python handlers.

    Merges:
    1) Explicit ``entry["contract"]`` (service/domain signature contracts),
    2) Live ``entry["live_target"]`` callable signature (for thin wrappers that
       forward ``**kw`` to a typed service function), and
    3) Direct AST inspection of ``kw.get(...)`` / ``kw[...]`` and explicit
       parameters on ``entry["handler"]``.

    Returns ``{"properties": {...}, "required": [...], "strict_contract": bool}``.
    """
    entry = get_handler(slug)
    if not entry:
        return {"properties": {}, "required": [], "strict_contract": False}

    properties: Dict[str, Any] = {}
    required: list[str] = []
    strict_contract = False
    ignored = {"organization_id", "created_by", "ai_execution_id", "kw", "kwargs"}

    contract = entry.get("contract")
    if contract:
        strict_contract = not bool(contract.get("accepts_extra"))
        uuid_set = set(contract.get("uuid_params") or ())
        for pname in contract.get("accepted") or ():
            if pname in ignored:
                continue
            properties[pname] = _infer_param_schema(pname, is_uuid=(pname in uuid_set))
        for req in contract.get("required") or ():
            if req not in ignored and req not in required:
                required.append(req)

    live_fn = _resolve_live_target(entry.get("live_target"))
    if live_fn is not None:
        try:
            sig = inspect.signature(live_fn)
            for pname, param in sig.parameters.items():
                if pname in ignored or param.kind in (
                    inspect.Parameter.VAR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                ):
                    continue
                if pname not in properties:
                    properties[pname] = _infer_param_schema(
                        pname,
                        is_uuid=("uuid" in str(param.annotation).lower()),
                        annotation=param.annotation,
                    )
                if param.default is inspect.Parameter.empty and pname not in required:
                    required.append(pname)
        except Exception:
            pass

    handler = entry.get("handler")
    if callable(handler):
        try:
            hsig = inspect.signature(handler)
            for pname, param in hsig.parameters.items():
                if pname in ignored or param.kind in (
                    inspect.Parameter.VAR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                ):
                    continue
                if pname not in properties:
                    properties[pname] = _infer_param_schema(pname, annotation=param.annotation)
                if param.default is inspect.Parameter.empty and pname not in required:
                    required.append(pname)

            src = textwrap.dedent(inspect.getsource(handler))
            tree = ast.parse(src)
            kw_keys: set[str] = set()
            req_kw_keys: set[str] = set()
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "kw"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    kw_keys.add(node.args[0].value)
                elif (
                    isinstance(node, ast.Subscript)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "kw"
                    and isinstance(node.slice, ast.Constant)
                    and isinstance(node.slice.value, str)
                ):
                    kw_keys.add(node.slice.value)
                    req_kw_keys.add(node.slice.value)
            for kname in sorted(kw_keys):
                if kname in ignored or kname in properties:
                    continue
                properties[kname] = _infer_param_schema(kname)
            for rk in sorted(req_kw_keys):
                if rk not in ignored and rk not in required and rk in properties:
                    required.append(rk)
        except Exception:
            pass

    return {
        "properties": properties,
        "required": required,
        "strict_contract": strict_contract,
    }





# ===================================================================
# PYDANTIC TOOL ARGUMENT MODELS (single source of truth for schemas)
# ===================================================================


class LineItemArgs(BaseModel):
    description: str = Field(..., description="Line item description or product/service name")
    quantity: float = Field(1.0, description="Quantity (>0)")
    unit_price: float = Field(0.0, description="Unit price")
    unit: Optional[str] = Field(None, description="Unit of measure")
    discount_amount: Optional[float] = Field(None, description="Line discount amount")
    tax_rate: Optional[float] = Field(None, description="Line tax rate percentage")
    line_total: Optional[float] = Field(None, description="Total amount for this line")
    product_id: Optional[str] = Field(None, description="Optional catalogue product UUID")
    service_id: Optional[str] = Field(None, description="Optional catalogue service UUID")
    account_id: Optional[str] = Field(None, description="Optional GL account UUID")
    is_inventory: Optional[bool] = Field(None, description="Whether this line is resale inventory")


class JournalLineArgs(BaseModel):
    account_id: Optional[str] = Field(None, description="GL account UUID")
    account_code: Optional[str] = Field(None, description="GL account code")
    account_name: Optional[str] = Field(None, description="GL account name")
    debit: float = Field(0.0, description="Debit amount (>= 0)")
    credit: float = Field(0.0, description="Credit amount (>= 0)")
    description: Optional[str] = Field(None, description="Line narration")


class AllowanceItemArgs(BaseModel):
    description: str = Field(..., description="Allowance description")
    amount: float = Field(..., description="Allowance amount")
    frequency: str = Field("monthly", description="Frequency: monthly, one-time, or annual")
    allowance_type: Optional[str] = Field(None, description="Allowance type")
    effective_from: Optional[str] = Field(None, description="Effective date (YYYY-MM-DD)")


# --- Customer ---
class SearchCustomerArgs(BaseModel):
    query: str = Field("", description="Search query (customer name or code)")
    limit: int = Field(25, description="Maximum results to return")


class GetCustomerArgs(BaseModel):
    customer_id: str = Field(..., description="Customer UUID")


class CreateCustomerArgs(BaseModel):
    name: str = Field(..., description="Customer name")
    customer_name: Optional[str] = Field(None, description="Alias for customer name")
    email: Optional[str] = Field(None, description="Email address")
    phone: Optional[str] = Field(None, description="Phone number")
    legal_name: Optional[str] = Field(None, description="Legal business name")
    tax_number: Optional[str] = Field(None, description="Tax / NTN number")
    strn: Optional[str] = Field(None, description="Sales Tax Registration Number (STRN)")
    sales_tax_status: Optional[str] = Field(None, description="Sales tax registration status")
    currency_code: str = Field("PKR", description="Currency code (default PKR)")
    payment_terms_days: int = Field(30, description="Payment terms in days")
    credit_limit: Optional[float] = Field(None, description="Credit limit")
    receivable_account_id: Optional[str] = Field(None, description="Receivable GL account UUID")
    notes: Optional[str] = Field(None, description="Additional notes")


class GetCustomerLedgerArgs(BaseModel):
    customer_id: str = Field(..., description="Customer UUID")


# --- Employee & Payroll ---
class SearchEmployeeArgs(BaseModel):
    query: str = Field("", description="Search query (name, code, department, or designation)")
    limit: int = Field(25, description="Maximum results to return")


class GetEmployeeArgs(BaseModel):
    employee: Optional[str] = Field(None, description="Employee name or code")
    employee_id: Optional[str] = Field(None, description="Employee UUID")


class CreateEmployeeArgs(BaseModel):
    full_name: str = Field(..., description="Employee full name")
    date_of_joining: str = Field(..., description="Date of joining (YYYY-MM-DD, DD/MM/YYYY, or TODAY)")
    basic_salary: float = Field(..., description="Monthly basic salary")
    email: Optional[str] = Field(None, description="Employee email")
    phone: Optional[str] = Field(None, description="Employee phone")
    department: Optional[str] = Field(None, description="Department name")
    designation: Optional[str] = Field(None, description="Job title / designation")
    employee_code: Optional[str] = Field(None, description="Employee code")
    cnic: Optional[str] = Field(None, description="CNIC / national ID")
    bank_account: Optional[str] = Field(None, description="Employee bank account")
    allowances: Optional[List[AllowanceItemArgs]] = Field(None, description="Optional employee allowances")


class SetEmployeeAllowancesArgs(BaseModel):
    employee: str = Field(..., description="Employee name, code, or UUID")
    allowances: List[AllowanceItemArgs] = Field(..., description="Structured allowances list")
    raw_text: Optional[str] = Field(None, description="Original natural-language allowance text")
    effective_from: Optional[str] = Field(None, description="Effective start date (YYYY-MM-DD)")


class RunPayrollArgs(BaseModel):
    transaction_date: Optional[str] = Field(None, description="Payroll date (YYYY-MM-DD)")
    payment_method: str = Field("ACCRUED", description="PAID (paid immediately) or ACCRUED (default, owed)")
    department: Optional[str] = Field(None, description="Filter by department")
    payment_account_id: Optional[str] = Field(None, description="Bank/Cash GL account UUID when PAID")
    salary_expense_account_id: Optional[str] = Field(None, description="Salaries expense GL account UUID")
    accrued_salaries_account_id: Optional[str] = Field(None, description="Accrued salaries GL account UUID")
    wht_payable_account_id: Optional[str] = Field(None, description="WHT payable u/s 149 GL account UUID")
    apply_income_tax: Optional[bool] = Field(None, description="Whether to apply Section 149 income tax")
    withholding_tax: Optional[bool] = Field(None, description="Alias for apply_income_tax")
    deduct_tax: Optional[bool] = Field(None, description="Alias for apply_income_tax")
    days_absent: Optional[int] = Field(0, description="Number of absent days")
    absences: Optional[int] = Field(None, description="Alias for days_absent")
    employee_absences: Optional[Dict[str, int]] = Field(None, description="Map of employee name/id to days absent")
    description: Optional[str] = Field(None, description="Payroll journal description")


class PayEmployeeSalaryArgs(BaseModel):
    employee: str = Field(..., description="Employee name, code, or UUID")
    amount: Optional[float] = Field(None, description="Optional explicit amount override")
    transaction_date: Optional[str] = Field(None, description="Payment date (YYYY-MM-DD)")
    payment_account_id: Optional[str] = Field(None, description="Bank/Cash GL account UUID")
    accrued_salaries_account_id: Optional[str] = Field(None, description="Accrued salaries GL account UUID")
    salary_expense_account_id: Optional[str] = Field(None, description="Salary expense GL account UUID")
    apply_income_tax: Optional[bool] = Field(None, description="Whether to apply Section 149 income tax")
    withholding_tax: Optional[bool] = Field(None, description="Alias for apply_income_tax")
    deduct_tax: Optional[bool] = Field(None, description="Alias for apply_income_tax")
    days_absent: Optional[int] = Field(0, description="Number of absent days")
    absences: Optional[int] = Field(None, description="Alias for days_absent")
    description: Optional[str] = Field(None, description="Payment description")


# --- Supplier & Payables/Receivables ---
class SearchSupplierArgs(BaseModel):
    query: str = Field("", description="Search query (supplier name or code)")
    limit: int = Field(25, description="Maximum results to return")


class GetSupplierArgs(BaseModel):
    supplier_id: str = Field(..., description="Supplier UUID")


class CreateSupplierArgs(BaseModel):
    name: str = Field(..., description="Supplier name")
    supplier_name: Optional[str] = Field(None, description="Alias for supplier name")
    email: Optional[str] = Field(None, description="Email address")
    phone: Optional[str] = Field(None, description="Phone number")
    legal_name: Optional[str] = Field(None, description="Legal business name")
    tax_number: Optional[str] = Field(None, description="Tax / NTN number")
    strn: Optional[str] = Field(None, description="Sales Tax Registration Number (STRN)")
    sales_tax_status: Optional[str] = Field(None, description="Sales tax registration status")
    currency_code: str = Field("PKR", description="Currency code (default PKR)")
    payment_terms_days: int = Field(30, description="Payment terms in days")
    credit_limit: Optional[float] = Field(None, description="Credit limit")
    payable_account_id: Optional[str] = Field(None, description="Payable GL account UUID")
    notes: Optional[str] = Field(None, description="Additional notes")


class GetSupplierLedgerArgs(BaseModel):
    supplier_id: str = Field(..., description="Supplier UUID")


class GetOpenPayablesArgs(BaseModel):
    supplier_id: Optional[str] = Field(None, description="Optional supplier UUID filter")
    supplier_name: Optional[str] = Field(None, description="Optional supplier name filter")


class GetOpenReceivablesArgs(BaseModel):
    customer_id: Optional[str] = Field(None, description="Optional customer UUID filter")
    customer_name: Optional[str] = Field(None, description="Optional customer name filter")


# --- Account ---
class SearchAccountArgs(BaseModel):
    query: str = Field("", description="Search query (account name or code)")


class GetChartOfAccountsArgs(BaseModel):
    account_type: Optional[str] = Field(None, description="Filter by ASSET, LIABILITY, EQUITY, REVENUE, or EXPENSE")


class CreateAccountArgs(BaseModel):
    name: str = Field(..., description="Account name")
    account_type: str = Field(..., description="Account type: ASSET, LIABILITY, EQUITY, REVENUE, or EXPENSE")
    code: Optional[str] = Field(None, description="Account code (or AUTO)")
    normal_balance: Optional[str] = Field(None, description="DEBIT or CREDIT (derived from account_type if omitted)")
    parent_account_id: Optional[str] = Field(None, description="Optional parent heading account UUID")
    parent_account_name: Optional[str] = Field(None, description="Optional parent heading name (reused or created)")
    is_control_account: bool = Field(False, description="Whether this is a control account")
    description: Optional[str] = Field(None, description="Account description")


# --- Invoice & Cash Sale ---
class CreateInvoiceArgs(BaseModel):
    customer_id: Optional[str] = Field(None, description="Customer UUID")
    customer_name: Optional[str] = Field(None, description="Customer name (resolved or created if customer_id omitted)")
    invoice_date: Optional[str] = Field(None, description="Invoice date (YYYY-MM-DD)")
    due_date: Optional[str] = Field(None, description="Due date (YYYY-MM-DD)")
    currency_code: str = Field("PKR", description="Currency code")
    items: Optional[List[LineItemArgs]] = Field(None, description="Invoice line items")
    subtotal: Optional[float] = Field(None, description="Subtotal before tax/discount")
    tax_total: float = Field(0.0, description="Total tax amount")
    discount_total: float = Field(0.0, description="Total discount amount")
    total: Optional[float] = Field(None, description="Grand total")
    amount: Optional[float] = Field(None, description="Total amount shorthand when items omitted")
    description: Optional[str] = Field(None, description="Description shorthand when items omitted")
    item_description: Optional[str] = Field(None, description="Item description shorthand")
    payment_terms_days: Optional[int] = Field(None, description="Payment terms in days")
    project_id: Optional[str] = Field(None, description="Optional project UUID")
    quotation_id: Optional[str] = Field(None, description="Optional source quotation UUID")
    notes: Optional[str] = Field(None, description="Notes")
    terms: Optional[str] = Field(None, description="Terms & conditions")
    tax_pricing_mode: Optional[str] = Field(None, description="Sales tax pricing mode: exclusive, inclusive, or exempt")
    tax_rate_percent: Optional[float] = Field(None, description="Sales tax rate percentage (e.g. 18.0)")
    tax_amount: Optional[float] = Field(None, description="Explicit sales tax amount")
    revenue_account_id: Optional[str] = Field(None, description="Optional target REVENUE ledger UUID")


class GetInvoiceArgs(BaseModel):
    invoice_id: Optional[str] = Field(None, description="Invoice UUID")
    invoice_number: Optional[str] = Field(None, description="Human invoice number, e.g. INV-000011")


class RecordCashSaleArgs(BaseModel):
    amount: float = Field(..., description="Total cash sale amount")
    transaction_date: Optional[str] = Field(None, description="Sale date (YYYY-MM-DD)")
    description: Optional[str] = Field(None, description="Sale description")
    items: Optional[List[LineItemArgs]] = Field(
        None,
        description="Stock-tracked goods or services sold: items=[{description, quantity, unit_price, product_id}] so COGS and stock ledger post accurately",
    )
    item_description: Optional[str] = Field(None, description="Single item description if items omitted")
    item: Optional[str] = Field(None, description="Alias for item_description")
    quantity: Optional[float] = Field(None, description="Quantity if single item")
    product_id: Optional[str] = Field(None, description="Optional catalogue product UUID")
    customer_id: Optional[str] = Field(None, description="Optional customer UUID")
    revenue_account_id: Optional[str] = Field(None, description="Optional revenue account UUID to credit directly")
    tax_pricing_mode: Optional[str] = Field(None, description="Tax pricing mode: exclusive, inclusive, or exempt")
    tax_rate_percent: Optional[float] = Field(None, description="Sales tax rate percentage")
    tax_amount: Optional[float] = Field(None, description="Explicit sales tax amount")


# --- Purchase & Cash Purchase ---
class CreatePurchaseBillArgs(BaseModel):
    supplier_id: str = Field(..., description="Supplier UUID")
    bill_date: Optional[str] = Field(None, description="Bill date (YYYY-MM-DD)")
    due_date: Optional[str] = Field(None, description="Due date (YYYY-MM-DD)")
    currency_code: str = Field("PKR", description="Currency code")
    subtotal: float = Field(0.0, description="Subtotal before tax/discount")
    tax_total: float = Field(0.0, description="Total tax amount")
    discount_total: float = Field(0.0, description="Total discount amount")
    total: float = Field(0.0, description="Grand total")
    payment_terms_days: Optional[int] = Field(None, description="Payment terms in days")
    supplier_invoice_ref: Optional[str] = Field(None, description="Supplier invoice reference")
    bill_number: Optional[str] = Field(None, description="Bill reference number")
    notes: Optional[str] = Field(None, description="Notes")
    items: Optional[List[LineItemArgs]] = Field(None, description="Purchase line items")
    account_id: Optional[str] = Field(None, description="Optional debit GL account UUID hint")
    transaction_nature: Optional[str] = Field(None, description="INVENTORY, FIXED_ASSET, or OPERATING_EXPENSE")
    payment_method: Optional[str] = Field(None, description="Optional immediate payment method (e.g. CASH)")


class GetPurchaseBillArgs(BaseModel):
    bill_id: str = Field(..., description="Purchase bill UUID or bill number (e.g. PUR-000013)")


class RecordCashPurchaseArgs(BaseModel):
    amount: float = Field(..., description="Total cash amount paid")
    transaction_date: Optional[str] = Field(None, description="Date of the purchase (YYYY-MM-DD)")
    description: Optional[str] = Field(None, description="What was purchased")
    transaction_nature: Optional[str] = Field(None, description="Transaction nature: INVENTORY, FIXED_ASSET, or OPERATING_EXPENSE")
    items: Optional[List[LineItemArgs]] = Field(
        None,
        description="Purchased items. For INVENTORY, pass items=[{description, quantity, unit_price}] so catalogue products are linked/created and stock units are received.",
    )
    account_id: Optional[str] = Field(None, description="Optional debit GL account UUID hint")
    payment_method: Optional[str] = Field("CASH", description="Payment method (CASH, BANK_TRANSFER, CHEQUE, CARD)")
    payment_type: Optional[str] = Field(None, description="Alias for payment_method")
    payment_channel: Optional[str] = Field(None, description="Alias for payment_method")
    bank_name: Optional[str] = Field(None, description="Bank name when settled via bank")


# --- Expense ---
class CreateExpenseArgs(BaseModel):
    description: str = Field(..., description="Expense description")
    subtotal: float = Field(..., description="Expense amount before tax")
    expense_date: Optional[str] = Field(None, description="Expense date (YYYY-MM-DD)")
    payee_name: Optional[str] = Field(None, description="Payee / vendor name")
    currency_code: str = Field("PKR", description="Currency code")
    tax_total: float = Field(0.0, description="Tax amount")
    total: Optional[float] = Field(None, description="Total amount")
    supplier_id: Optional[str] = Field(None, description="Optional supplier UUID")
    category_id: Optional[str] = Field(None, description="Optional expense category UUID")
    payment_mode: str = Field("CASH", description="Payment mode: CASH, BANK_TRANSFER, CREDIT, etc.")
    account_id: Optional[str] = Field(None, description="Optional expense GL account UUID hint")


class ClassifyExpenseArgs(BaseModel):
    description: str = Field("", description="Expense description to classify")
    amount: float = Field(0.0, description="Expense amount")


class RecordExpensePaymentArgs(BaseModel):
    supplier_id: Optional[str] = Field(None, description="Supplier/payee UUID")
    amount: float = Field(..., description="Payment amount")
    payment_date: Optional[str] = Field(None, description="Payment date (YYYY-MM-DD)")
    payment_method: str = Field("BANK_TRANSFER", description="Payment method: BANK_TRANSFER or CASH")
    currency_code: str = Field("PKR", description="Currency code")
    bank_account_id: Optional[str] = Field(None, description="Bank account UUID")
    cash_account_id: Optional[str] = Field(None, description="Cash account UUID")
    bank_name: Optional[str] = Field(None, description="Bank name")
    reference: Optional[str] = Field(None, description="Payment reference")
    notes: Optional[str] = Field(None, description="Notes")
    bill_id: Optional[str] = Field(None, description="Optional bill UUID")
    transaction_nature: Optional[str] = Field(None, description="Optional transaction nature")
    wht_rate_percent: Optional[float] = Field(None, description="Withholding tax rate percentage")
    wht_amount: Optional[float] = Field(None, description="Withholding tax amount")
    wht_account_id: Optional[str] = Field(None, description="WHT payable GL account UUID")


# --- Payment ---
class RecordCustomerReceiptArgs(BaseModel):
    customer_id: Optional[str] = Field(None, description="Customer UUID")
    customer_name: Optional[str] = Field(None, description="Customer name")
    amount: float = Field(..., description="Receipt amount")
    receipt_date: Optional[str] = Field(None, description="Receipt date (YYYY-MM-DD)")
    payment_method: str = Field("BANK_TRANSFER", description="BANK_TRANSFER or CASH")
    payment_mode: Optional[str] = Field(None, description="Alias for payment_method")
    currency_code: str = Field("PKR", description="Currency code")
    bank_account_id: Optional[str] = Field(None, description="Bank account UUID")
    cash_account_id: Optional[str] = Field(None, description="Cash account UUID")
    bank_name: Optional[str] = Field(None, description="Bank name")
    reference: Optional[str] = Field(None, description="Receipt reference")
    notes: Optional[str] = Field(None, description="Notes")
    invoice_id: Optional[str] = Field(None, description="Target invoice UUID")
    invoice_number: Optional[str] = Field(None, description="Target invoice number")
    transaction_nature: Optional[str] = Field(None, description="Optional nature (e.g. ADVANCE)")
    wht_rate_percent: Optional[float] = Field(None, description="Withholding tax rate percentage")
    wht_rate: Optional[float] = Field(None, description="Alias for wht_rate_percent")
    withholding_tax_rate: Optional[float] = Field(None, description="Alias for wht_rate_percent")


class RecordSupplierPaymentArgs(BaseModel):
    supplier_id: Optional[str] = Field(None, description="Supplier UUID")
    supplier_name: Optional[str] = Field(None, description="Supplier name")
    amount: float = Field(..., description="Payment amount")
    payment_date: Optional[str] = Field(None, description="Payment date (YYYY-MM-DD)")
    payment_method: str = Field("BANK_TRANSFER", description="BANK_TRANSFER or CASH")
    payment_mode: Optional[str] = Field(None, description="Alias for payment_method")
    currency_code: str = Field("PKR", description="Currency code")
    bank_account_id: Optional[str] = Field(None, description="Bank account UUID")
    cash_account_id: Optional[str] = Field(None, description="Cash account UUID")
    bank_name: Optional[str] = Field(None, description="Bank name")
    reference: Optional[str] = Field(None, description="Payment reference")
    notes: Optional[str] = Field(None, description="Notes")
    bill_id: Optional[str] = Field(None, description="Target purchase bill UUID")
    bill_number: Optional[str] = Field(None, description="Target purchase bill number")
    transaction_nature: Optional[str] = Field(None, description="Optional nature (e.g. ADVANCE)")
    wht_rate_percent: Optional[float] = Field(None, description="Section 153 WHT rate percentage")
    wht_rate: Optional[float] = Field(None, description="Alias for wht_rate_percent")
    withholding_tax_rate: Optional[float] = Field(None, description="Alias for wht_rate_percent")
    wht_amount: Optional[float] = Field(None, description="Explicit WHT amount")
    wht_account_id: Optional[str] = Field(None, description="WHT payable GL account UUID")


# --- Bank ---
class ListBankAccountsArgs(BaseModel):
    is_active: Optional[bool] = Field(None, description="Filter by active status")


class CreateBankAccountArgs(BaseModel):
    account_name: str = Field(..., description="Bank account display name")
    bank_name: str = Field(..., description="Bank institution name")
    account_number_masked: Optional[str] = Field(None, description="Masked account number (e.g. ****1234)")
    iban: Optional[str] = Field(None, description="IBAN")
    branch_code: Optional[str] = Field(None, description="Branch code")
    currency_code: str = Field("PKR", description="Currency code")
    is_default: bool = Field(False, description="Whether this is the default bank account")


class RecordBankTransferArgs(BaseModel):
    source_bank_account_id: str = Field(..., description="Source bank account UUID or name")
    destination_bank_account_id: str = Field(..., description="Destination bank account UUID or name")
    amount: float = Field(..., description="Transfer amount")
    transfer_date: Optional[str] = Field(None, description="Transfer date (YYYY-MM-DD)")
    reference: Optional[str] = Field(None, description="Transfer reference")
    notes: Optional[str] = Field(None, description="Notes")


# --- Journal ---
class PrepareJournalArgs(BaseModel):
    transaction_date: str = Field(..., description="Transaction date (YYYY-MM-DD)")
    description: str = Field(..., description="Journal narration")
    lines: List[JournalLineArgs] = Field(..., description="Balanced debit/credit journal lines")
    source_type: Optional[str] = Field(None, description="Source document type")
    source_id: Optional[str] = Field(None, description="Source document UUID")
    currency_code: str = Field("PKR", description="Currency code")


class ValidateJournalArgs(BaseModel):
    entry_id: str = Field(..., description="Journal entry UUID")


class PostJournalArgs(BaseModel):
    entry_id: str = Field(..., description="Journal entry UUID")


class ReverseJournalArgs(BaseModel):
    entry_id: str = Field(..., description="Journal entry UUID")
    reason: Optional[str] = Field(None, description="Reason for reversal")


class CreateCompoundJournalArgs(BaseModel):
    transaction_date: Optional[str] = Field(None, description="Transaction date (YYYY-MM-DD)")
    description: str = Field("Compound journal entry", description="Journal narration")
    lines: List[JournalLineArgs] = Field(..., description="Balanced debit/credit lines")
    entry_type: str = Field("MANUAL", description="Entry type")
    currency_code: str = Field("PKR", description="Currency code")
    user_id: Optional[str] = Field(None, description="Optional user UUID")


# --- Loans ---
class RecordLoanArgs(BaseModel):
    direction: str = Field(..., description="BORROWED or GIVEN")
    narration: str = Field(..., description="Unique descriptive narration identifying the loan facility")
    counterparty: str = Field(..., description="Lender or borrower name")
    principal: float = Field(..., description="Principal loan amount")
    loan_date: Optional[str] = Field(None, description="Loan start date (YYYY-MM-DD)")
    first_payment_date: Optional[str] = Field(None, description="First installment due date (YYYY-MM-DD)")
    tenure_months: int = Field(..., description="Total tenure in months")
    frequency: str = Field("MONTHLY", description="MONTHLY, QUARTERLY, SEMI_ANNUAL, ANNUALLY, or CUSTOM")
    interest_rate: float = Field(0.0, description="Annual interest rate percentage")
    interest_method: str = Field("REDUCING", description="REDUCING or FLAT")
    custom_interval_months: Optional[int] = Field(None, description="Interval months when frequency=CUSTOM")
    grace_months: int = Field(0, description="Grace period in months")
    balloon_amount: float = Field(0.0, description="Balloon payment at maturity")
    fees_charges: float = Field(0.0, description="Upfront fees/charges")
    purpose: Optional[str] = Field(None, description="Loan purpose")
    currency_code: str = Field("PKR", description="Currency code")
    cash_account_id: Optional[str] = Field(None, description="Optional cash/bank GL account UUID")
    party_id: Optional[str] = Field(None, description="Optional party UUID")


class RecordLoanRepaymentArgs(BaseModel):
    loan_id: str = Field(..., description="Loan UUID")
    installment_no: int = Field(..., description="Installment number to settle")
    amount_paid: Optional[float] = Field(None, description="Amount paid override")
    paid_date: Optional[str] = Field(None, description="Payment date (YYYY-MM-DD)")


class ListLoansArgs(BaseModel):
    direction: Optional[str] = Field(None, description="Filter by BORROWED or GIVEN")
    status: Optional[str] = Field(None, description="Filter by loan status")


class GetLoanScheduleArgs(BaseModel):
    loan_id: str = Field(..., description="Loan UUID")


class CheckDueLoanInstallmentsArgs(BaseModel):
    as_of: Optional[str] = Field(None, description="Check due installments as of date (YYYY-MM-DD)")


class RecordLoanRestructureArgs(BaseModel):
    loan_id: str = Field(..., description="Loan UUID")
    first_payment_date: str = Field(..., description="New first payment date (YYYY-MM-DD)")
    tenure_months: int = Field(..., description="New tenure in months")
    frequency: str = Field("MONTHLY", description="Repayment frequency")
    interest_rate: float = Field(0.0, description="New annual interest rate percentage")
    interest_method: str = Field("REDUCING", description="REDUCING or FLAT")
    custom_interval_months: Optional[int] = Field(None, description="Custom interval months")
    grace_months: int = Field(0, description="Grace months")
    balloon_amount: float = Field(0.0, description="Balloon amount")
    reason: Optional[str] = Field(None, description="Reason for restructuring")


class WriteOffLoanArgs(BaseModel):
    loan_id: str = Field(..., description="Loan UUID")
    write_off_date: Optional[str] = Field(None, description="Write-off date (YYYY-MM-DD)")
    reason: Optional[str] = Field(None, description="Reason for write-off")


# --- Reporting ---
class GetGeneralLedgerArgs(BaseModel):
    from_date: Optional[str] = Field(None, description="Start date (YYYY-MM-DD)")
    to_date: Optional[str] = Field(None, description="End date (YYYY-MM-DD)")
    account_id: Optional[str] = Field(None, description="Optional account UUID filter")
    limit: int = Field(500, description="Maximum rows")


class GetTrialBalanceArgs(BaseModel):
    pass


class GetProfitLossArgs(BaseModel):
    pass


class GetBalanceSheetArgs(BaseModel):
    pass


class GetCashFlowArgs(BaseModel):
    pass


class ListExpensesArgs(BaseModel):
    from_date: Optional[str] = Field(None, description="Filter from date (YYYY-MM-DD)")
    to_date: Optional[str] = Field(None, description="Filter to date (YYYY-MM-DD)")


class GenerateReportArgs(BaseModel):
    report_type: str = Field(..., description="Report type")
    from_date: Optional[str] = Field(None, description="Start date (YYYY-MM-DD)")
    to_date: Optional[str] = Field(None, description="End date (YYYY-MM-DD)")
    account_id: Optional[str] = Field(None, description="Account UUID")
    customer_id: Optional[str] = Field(None, description="Customer UUID")
    supplier_id: Optional[str] = Field(None, description="Supplier UUID")
    project_id: Optional[str] = Field(None, description="Project UUID")
    limit: int = Field(500, description="Maximum rows")


# --- Project ---
class CreateProjectArgs(BaseModel):
    name: str = Field(..., description="Project name")
    project_code: Optional[str] = Field(None, description="Project code")
    description: Optional[str] = Field(None, description="Project description")
    customer_id: Optional[str] = Field(None, description="Customer UUID")
    start_date: Optional[str] = Field(None, description="Start date (YYYY-MM-DD)")
    end_date: Optional[str] = Field(None, description="End date (YYYY-MM-DD)")
    budget: Optional[float] = Field(None, description="Project budget")
    currency_code: str = Field("PKR", description="Currency code")
    billing_type: Optional[str] = Field(None, description="Billing type")
    status: str = Field("PLANNING", description="Project status")


class GetProjectArgs(BaseModel):
    project_id: str = Field(..., description="Project UUID")


class GetProjectProfitabilityArgs(BaseModel):
    project_id: str = Field(..., description="Project UUID")


# --- Purchase Orders, Quotations, Credit Notes, Purchase Returns ---
class CreatePurchaseOrderArgs(BaseModel):
    supplier_id: Optional[str] = Field(None, description="Supplier UUID")
    supplier_name: Optional[str] = Field(None, description="Supplier name")
    party_name: Optional[str] = Field(None, description="Alias for supplier_name")
    counterparty: Optional[str] = Field(None, description="Alias for supplier_name")
    items: Optional[List[LineItemArgs]] = Field(None, description="Order line items [{description, quantity, unit_price}]")
    product_name: Optional[str] = Field(None, description="Single item product name")
    item_name: Optional[str] = Field(None, description="Alias for product_name")
    description: Optional[str] = Field(None, description="Single item description")
    quantity: Optional[float] = Field(None, description="Single item quantity")
    unit_price: Optional[float] = Field(None, description="Single item unit price")
    price: Optional[float] = Field(None, description="Alias for unit_price")
    amount: Optional[float] = Field(None, description="Total amount if single item")
    status: str = Field("RFQ", description="Status: RFQ or ORDERED")
    order_date: Optional[str] = Field(None, description="Order date (YYYY-MM-DD)")
    date: Optional[str] = Field(None, description="Alias for order_date")
    expected_delivery_date: Optional[str] = Field(None, description="Expected delivery date (YYYY-MM-DD)")
    transaction_nature: Optional[str] = Field(None, description="Optional transaction nature (e.g. INVENTORY)")
    notes: Optional[str] = Field(None, description="Notes")
    terms: Optional[str] = Field(None, description="Terms & conditions")
    tax_amount: Optional[float] = Field(None, description="Optional total tax amount across lines")
    tax_rate_percent: Optional[float] = Field(None, description="Optional sales tax rate percentage (e.g. 18)")
    tax_rate: Optional[float] = Field(None, description="Alias for tax_rate_percent")


class GetPurchaseOrderArgs(BaseModel):
    order_id: Optional[str] = Field(None, description="Purchase order UUID")
    po_number: Optional[str] = Field(None, description="PO number")
    query: Optional[str] = Field(None, description="Search query")


class CreateQuotationArgs(BaseModel):
    customer_id: Optional[str] = Field(None, description="Customer UUID")
    customer_name: Optional[str] = Field(None, description="Customer name")
    items: List[LineItemArgs] = Field(..., description="Quotation line items")
    quotation_date: Optional[str] = Field(None, description="Quotation date (YYYY-MM-DD)")
    valid_until: Optional[str] = Field(None, description="Valid until date (YYYY-MM-DD)")
    currency_code: Optional[str] = Field("PKR", description="Currency code")
    project_id: Optional[str] = Field(None, description="Optional project UUID")
    notes: Optional[str] = Field(None, description="Notes")
    terms: Optional[str] = Field(None, description="Terms & conditions")


class ConvertQuotationArgs(BaseModel):
    quotation_id: str = Field(..., description="Quotation UUID")
    invoice_date: Optional[str] = Field(None, description="Invoice date (YYYY-MM-DD)")
    due_date: Optional[str] = Field(None, description="Due date (YYYY-MM-DD)")
    payment_terms_days: Optional[int] = Field(None, description="Payment terms in days")
    notes: Optional[str] = Field(None, description="Notes")
    terms: Optional[str] = Field(None, description="Terms & conditions")


class CreateCreditNoteArgs(BaseModel):
    customer_id: Optional[str] = Field(None, description="Customer UUID")
    customer_name: Optional[str] = Field(None, description="Customer name")
    invoice_id: Optional[str] = Field(None, description="Source invoice UUID")
    invoice_number: Optional[str] = Field(None, description="Source invoice number (e.g. INV-000011)")
    items: Optional[List[LineItemArgs]] = Field(None, description="Credit note line items")
    reason: str = Field(..., description="Reason for credit note")
    credit_note_date: Optional[str] = Field(None, description="Credit note date (YYYY-MM-DD)")
    currency_code: Optional[str] = Field("PKR", description="Currency code")
    amount: Optional[float] = Field(None, description="Return amount when items omitted")
    quantity: Optional[float] = Field(None, description="Return quantity when items omitted")
    description: Optional[str] = Field(None, description="Return item description")
    item_description: Optional[str] = Field(None, description="Alias for description")


class CreatePurchaseReturnArgs(BaseModel):
    supplier_id: Optional[str] = Field(None, description="Supplier UUID")
    supplier_name: Optional[str] = Field(None, description="Supplier name")
    bill_id: Optional[str] = Field(None, description="Source purchase bill UUID")
    bill_number: Optional[str] = Field(None, description="Source purchase bill number (e.g. PUR-000013)")
    items: Optional[List[LineItemArgs]] = Field(None, description="Purchase return line items")
    reason: str = Field(..., description="Reason for purchase return")
    return_date: Optional[str] = Field(None, description="Purchase return date (YYYY-MM-DD)")
    currency_code: Optional[str] = Field("PKR", description="Currency code")
    amount: Optional[float] = Field(None, description="Return amount when items omitted")
    quantity: Optional[float] = Field(None, description="Return quantity when items omitted")
    description: Optional[str] = Field(None, description="Return item description")
    item_description: Optional[str] = Field(None, description="Alias for description")


# --- Product & Service Catalogue ---
class SearchProductArgs(BaseModel):
    query: str = Field("", description="Product name or SKU query")
    limit: int = Field(25, description="Maximum results")


class GetInventoryStatusArgs(BaseModel):
    product_name: Optional[str] = Field(None, description="Optional product name filter")
    name: Optional[str] = Field(None, description="Alias for product_name")
    query: Optional[str] = Field(None, description="Search query")
    only_low_stock: bool = Field(False, description="Only show low/out-of-stock products")
    out_of_stock: bool = Field(False, description="Alias for only_low_stock")


class CreateProductArgs(BaseModel):
    name: str = Field(..., description="Product name")
    product_name: Optional[str] = Field(None, description="Alias for name")
    product_code: Optional[str] = Field(None, description="Optional SKU / product code")
    description: Optional[str] = Field(None, description="Product description")
    unit: Optional[str] = Field(None, description="Unit of measure (e.g. pcs, kg)")
    is_stock_tracked: bool = Field(False, description="True only when user confirms resale stock tracking")
    is_inventory: bool = Field(False, description="Alias for is_stock_tracked")
    unit_price: float = Field(0.0, description="Selling price per unit")
    sales_price: Optional[float] = Field(None, description="Alias for unit_price")
    cost_price: Optional[float] = Field(None, description="Purchase/cost price per unit")
    revenue_account_id: Optional[str] = Field(None, description="Revenue GL account UUID")
    tax_rate_id: Optional[str] = Field(None, description="Tax rate UUID")
    category_id: Optional[str] = Field(None, description="Category UUID")


class UpdateProductArgs(BaseModel):
    product_id: Optional[str] = Field(None, description="Product UUID")
    name: Optional[str] = Field(None, description="Product name (lookup key or new name)")
    description: Optional[str] = Field(None, description="Updated description")
    unit: Optional[str] = Field(None, description="Updated unit")
    unit_price: Optional[float] = Field(None, description="Updated selling price")
    cost_price: Optional[float] = Field(None, description="Updated cost price")
    is_stock_tracked: Optional[bool] = Field(None, description="Updated stock-tracking flag")
    is_active: Optional[bool] = Field(None, description="Active flag")


class DeleteProductArgs(BaseModel):
    product_id: Optional[str] = Field(None, description="Product UUID")
    name: Optional[str] = Field(None, description="Product name")


class SearchServiceArgs(BaseModel):
    query: str = Field("", description="Service name or code query")
    limit: int = Field(25, description="Maximum results")


class CreateServiceArgs(BaseModel):
    name: str = Field(..., description="Service name")
    service_name: Optional[str] = Field(None, description="Alias for name")
    service_code: Optional[str] = Field(None, description="Optional service code")
    description: Optional[str] = Field(None, description="Service description")
    billing_unit: str = Field("HOUR", description="Billing unit: HOUR, DAY, MONTH, FIXED, or ITEM")
    standard_rate: float = Field(0.0, description="Standard billing rate")
    sales_price: Optional[float] = Field(None, description="Alias for standard_rate")
    cost_rate: Optional[float] = Field(None, description="Cost rate")
    category_id: Optional[str] = Field(None, description="Category UUID")
    revenue_account_id: Optional[str] = Field(None, description="Revenue GL account UUID")
    tax_rate_id: Optional[str] = Field(None, description="Tax rate UUID")


class UpdateServiceArgs(BaseModel):
    service_id: Optional[str] = Field(None, description="Service UUID")
    name: Optional[str] = Field(None, description="Service name")
    description: Optional[str] = Field(None, description="Updated description")
    billing_unit: Optional[str] = Field(None, description="Updated billing unit")
    standard_rate: Optional[float] = Field(None, description="Updated standard rate")
    cost_rate: Optional[float] = Field(None, description="Updated cost rate")
    is_active: Optional[bool] = Field(None, description="Active flag")


class DeleteServiceArgs(BaseModel):
    service_id: Optional[str] = Field(None, description="Service UUID")
    name: Optional[str] = Field(None, description="Service name")


# --- Fixed Assets ---
class SearchFixedAssetArgs(BaseModel):
    query: str = Field("", description="Search query (asset name or code)")
    limit: int = Field(25, description="Maximum results")


class GetFixedAssetArgs(BaseModel):
    asset_id: str = Field(..., description="Fixed asset UUID")


class RegisterFixedAssetArgs(BaseModel):
    name: str = Field(..., description="Asset name")
    purchase_cost: float = Field(..., description="Acquisition cost")
    transaction_date: Optional[str] = Field(None, description="Acquisition date (YYYY-MM-DD)")
    payment_method: str = Field("CASH", description="CASH, BANK_TRANSFER, or CREDIT")
    supplier_id: Optional[str] = Field(None, description="Supplier UUID if credit/supplier purchase")
    supplier_name: Optional[str] = Field(None, description="Supplier name")
    asset_account_id: Optional[str] = Field(None, description="Existing Fixed Asset GL account UUID")
    asset_account_name: Optional[str] = Field(None, description="Name for new Fixed Asset GL account if none exists")
    payment_account_id: Optional[str] = Field(None, description="Cash/Bank GL account UUID")
    useful_life_years: Optional[int] = Field(None, description="Useful life in years")
    depreciation_method: str = Field("STRAIGHT_LINE", description="STRAIGHT_LINE or REDUCING_BALANCE")
    salvage_value: float = Field(0.0, description="Residual / salvage value")
    description: Optional[str] = Field(None, description="Asset description")
    category_id: Optional[str] = Field(None, description="Asset category UUID")
    depreciation_expense_account_id: Optional[str] = Field(None, description="Depreciation expense GL account UUID")
    accumulated_depreciation_account_id: Optional[str] = Field(None, description="Accumulated depreciation GL account UUID")


class DisposeFixedAssetArgs(BaseModel):
    asset_id: Optional[str] = Field(None, description="Fixed asset UUID")
    asset_name: Optional[str] = Field(None, description="Fixed asset name")
    disposal_amount: float = Field(0.0, description="Disposal proceeds amount")
    transaction_date: Optional[str] = Field(None, description="Disposal date (YYYY-MM-DD)")
    disposal_type: str = Field("DISPOSAL", description="DISPOSAL, SALE, or WRITE_OFF")
    proceeds_account_id: Optional[str] = Field(None, description="Cash/Bank proceeds GL account UUID")
    gain_loss_account_id: Optional[str] = Field(None, description="Gain/loss on disposal GL account UUID")


class RecordAssetDepreciationArgs(BaseModel):
    asset_id: Optional[str] = Field(None, description="Fixed asset UUID")
    asset_name: Optional[str] = Field(None, description="Fixed asset name")
    depreciation_amount: Optional[float] = Field(None, description="Depreciation amount")
    transaction_date: Optional[str] = Field(None, description="Depreciation date (YYYY-MM-DD)")
    depreciation_expense_account_id: Optional[str] = Field(None, description="Depreciation expense GL account UUID")
    accumulated_depreciation_account_id: Optional[str] = Field(None, description="Accumulated depreciation GL account UUID")


# --- Financial Health ---
class CalculateHealthArgs(BaseModel):
    pass


class GetHealthArgs(BaseModel):
    pass


# --- Recurring ---
class CreateRecurringTemplateArgs(BaseModel):
    name: str = Field(..., description="Template name")
    frequency: str = Field(..., description="Recurrence frequency (MONTHLY, WEEKLY, QUARTERLY, ANNUALLY)")
    next_due_date: str = Field(..., description="Next due date (YYYY-MM-DD)")
    journal_template: Dict[str, Any] = Field(..., description="Balanced journal template payload")
    description: Optional[str] = Field(None, description="Template description")
    auto_post: bool = Field(False, description="Whether generated journals auto-post")
    reminder_days: int = Field(3, description="Reminder lead days")
    source_type: str = Field("recurring", description="Source type")


class GetRecurringTemplatesArgs(BaseModel):
    status: Optional[str] = Field(None, description="Filter by template status")
    limit: int = Field(100, description="Maximum templates")


class GetRecurringTemplateArgs(BaseModel):
    template_id: str = Field(..., description="Recurring template UUID")


class UpdateRecurringTemplateArgs(BaseModel):
    template_id: str = Field(..., description="Recurring template UUID")
    status: str = Field(..., description="Target status: ACTIVE, PAUSED, COMPLETED, or CANCELLED")


class GenerateRecurringArgs(BaseModel):
    as_of: Optional[str] = Field(None, description="Generate due recurring journals as of date (YYYY-MM-DD)")


class GetRecurringExecutionsArgs(BaseModel):
    template_id: Optional[str] = Field(None, description="Optional recurring template UUID filter")
    limit: int = Field(100, description="Maximum executions")


# --- Document Status, Tax, Leave Policy, Discovery ---
class UpdateDocumentStatusArgs(BaseModel):
    document_type: str = Field(..., description="Document type: purchase_bill, purchase_order, invoice, quotation, or product")
    target_status: str = Field(..., description="Target status")
    reference_numbers: Optional[List[str]] = Field(None, description="List of document reference numbers for bulk update")
    document_reference: Optional[str] = Field(None, description="Single document reference number or UUID")
    reason: Optional[str] = Field(None, description="Optional reason for status change")
    payment_method: Optional[str] = Field(None, description="Payment settlement choice when billing a PO/GRN: BANK_TRANSFER, CASH, CHEQUE, CARD, or CREDIT")
    bank_account_id: Optional[str] = Field(None, description="Bank account UUID when settled via bank")
    cash_account_id: Optional[str] = Field(None, description="Cash account UUID when settled via cash")
    bank_name: Optional[str] = Field(None, description="Bank name when settled via bank")
    payment_date: Optional[str] = Field(None, description="Payment date (YYYY-MM-DD)")
    payment_reference: Optional[str] = Field(None, description="Payment reference or cheque number")
    wht_rate_percent: Optional[float] = Field(None, description="Optional Section 153 WHT rate percentage")
    wht_amount: Optional[float] = Field(None, description="Optional Section 153 WHT deducted amount")


class GetOrganizationTaxProfileArgs(BaseModel):
    pass


class SetOrganizationTaxProfileArgs(BaseModel):
    is_sales_tax_registered: Optional[bool] = Field(None, description="Whether organization is registered for sales tax")
    tax_authority: Optional[str] = Field(None, description="Tax authority: FBR, PRA, SRB, KPRA, or BRA")
    default_tax_pricing: Optional[str] = Field(None, description="Default tax pricing mode: exclusive, inclusive, or exempt")
    sales_tax_rate: Optional[float] = Field(None, description="Sales tax rate percentage (e.g. 18.0)")


class GetOrganizationLeavePolicyArgs(BaseModel):
    pass


class SetOrganizationLeavePolicyArgs(BaseModel):
    monthly_allowed_leaves: Optional[int] = Field(None, description="Monthly allowed paid leaves")
    annual_allowed_leaves: Optional[int] = Field(None, description="Annual allowed paid leaves")
    standard_working_days: Optional[int] = Field(None, description="Standard working days per month (e.g. 30)")


class DiscoverErpCapabilitiesArgs(BaseModel):
    query: Optional[str] = Field(None, description="Search keyword for tools, modules, or endpoints")
    section: Optional[str] = Field(None, description="ERP module/section filter")
    task: Optional[str] = Field(None, description="Specific task filter")
    include_http_routes: bool = Field(True, description="Include matching FastAPI HTTP routes")


# ===================================================================

# CUSTOMER TOOLS

# ===================================================================



async def _search_customer(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await customer_service.search(organization_id, query=kw.get("query", ""), limit=kw.get("limit", 25))

    return ToolResult(tool_name="search_customer", success=True, data=data)



async def _get_customer(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await customer_service.get(organization_id, customer_id=uuid.UUID(kw["customer_id"]))

    return ToolResult(tool_name="get_customer", success=True, data=data)



async def _create_customer(organization_id: uuid.UUID, **kw) -> ToolResult:

    if "customer_name" in kw and "name" not in kw:
        kw["name"] = kw.pop("customer_name")

    data = await customer_service.create(organization_id, **kw)

    return ToolResult(tool_name="create_customer", success=True, data=data)



async def _get_customer_ledger(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await customer_service.get_ledger(organization_id, customer_id=uuid.UUID(kw["customer_id"]))

    return ToolResult(tool_name="get_customer_ledger", success=True, data=data)



# ===================================================================

# SUPPLIER TOOLS

# ===================================================================



async def _search_supplier(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await supplier_service.search(organization_id, query=kw.get("query", ""), limit=kw.get("limit", 25))

    return ToolResult(tool_name="search_supplier", success=True, data=data)



async def _get_supplier(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await supplier_service.get(organization_id, supplier_id=uuid.UUID(kw["supplier_id"]))

    return ToolResult(tool_name="get_supplier", success=True, data=data)



async def _create_supplier(organization_id: uuid.UUID, **kw) -> ToolResult:

    if "supplier_name" in kw and "name" not in kw:
        kw["name"] = kw.pop("supplier_name")

    data = await supplier_service.create(organization_id, **kw)

    return ToolResult(tool_name="create_supplier", success=True, data=data)



async def _get_supplier_ledger(organization_id: uuid.UUID, **kw) -> ToolResult:
    data = await supplier_service.get_ledger(organization_id, supplier_id=uuid.UUID(kw["supplier_id"]))
    return ToolResult(tool_name="get_supplier_ledger", success=True, data=data)


async def _get_open_payables(organization_id: uuid.UUID, **kw) -> ToolResult:
    supplier_id = kw.get("supplier_id")
    supplier_name = kw.get("supplier_name")
    if not supplier_id and supplier_name and str(supplier_name).strip().lower() not in ("all", "any", "bills", "supplier bills"):
        supp_matches = await supplier_service.search(organization_id, query=str(supplier_name))
        if supp_matches:
            supplier_id = supp_matches[0]["id"]
    sid = None
    if supplier_id:
        try:
            sid = uuid.UUID(str(supplier_id))
        except (ValueError, TypeError):
            sid = None
    data = await supplier_service.get_open_payables(organization_id, supplier_id=sid)
    return ToolResult(tool_name="get_open_payables", success=True, data=data)


async def _get_open_receivables(organization_id: uuid.UUID, **kw) -> ToolResult:
    customer_id = kw.get("customer_id")
    customer_name = kw.get("customer_name")
    if not customer_id and customer_name and str(customer_name).strip().lower() not in ("all", "any", "invoices", "customer invoices"):
        cust_matches = await customer_service.search(organization_id, query=str(customer_name))
        if cust_matches:
            customer_id = cust_matches[0]["id"]
    cid = None
    if customer_id:
        try:
            cid = uuid.UUID(str(customer_id))
        except (ValueError, TypeError):
            cid = None
    data = await customer_service.get_open_receivables(organization_id, customer_id=cid)
    return ToolResult(tool_name="get_open_receivables", success=True, data=data)



# ===================================================================

# ACCOUNT TOOLS

# ===================================================================



async def _search_account(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await account_repo.search_accounts(organization_id, query=kw.get("query", ""))

    return ToolResult(tool_name="search_account", success=True, data=data)



async def _get_chart_of_accounts(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await account_repo.get_chart_of_accounts(organization_id, account_type=kw.get("account_type"))

    return ToolResult(tool_name="get_chart_of_accounts", success=True, data=data)



#: Normal balance by account type — used only when creating a MISSING

#: section HEADING for ``parent_account_name``; the heading's shape

#: defaults to the child's type (a parent is never invented from thin air).

_NORMAL_BY_TYPE = {

    "ASSET": "DEBIT",

    "EXPENSE": "DEBIT",

    "LIABILITY": "CREDIT",

    "EQUITY": "CREDIT",

    "REVENUE": "CREDIT",

}





async def _create_account(organization_id: uuid.UUID, **kw) -> ToolResult:

    # Explicit account-creation requests MUST NOT fail on a colliding code

    # (a suggested code such as 6150 may already exist; the unique constraint

    # would fire and the operation would silently degrade to the default

    # expense account).  Resolve a free code in the same numbering

    # series BEFORE the insert; the DB unique constraint remains the

    # last line of defence.

    requested_code = str(kw.get("code") or "").strip()
    _auto_code = not requested_code or requested_code.upper() == "AUTO"

    requested_name = str(kw.get("name") or "").strip()

    _child_type = str(kw.get("account_type") or "").strip().upper()

    if _auto_code:
        _DEFAULT_STARTING_CODES = {
            "ASSET": "1500",
            "LIABILITY": "2100",
            "EQUITY": "3100",
            "REVENUE": "4000",
            "EXPENSE": "6100",
        }
        requested_code = _DEFAULT_STARTING_CODES.get(_child_type, "6100")
        kw["code"] = requested_code

    if not kw.get("normal_balance") and _child_type in _NORMAL_BY_TYPE:
        kw["normal_balance"] = _NORMAL_BY_TYPE[_child_type]



    # Search-before-create (P2): an exact (case/trim-insensitive) name match

    # means the requested ledger already exists — REUSE it.  The unique

    # constraint only guards (organization_id, code); without this check an

    # explicit "create Rent Expense - Building A" request could create a

    # second ledger with the same name under a different code.

    if requested_name:

        try:

            candidates = await account_repo.search_accounts(

                organization_id, query=requested_name, limit=25

            )

        except Exception as exc:  # noqa: BLE001 — search is best-effort

            log.warning("tools.create_account.search_failed", error=str(exc)[:200])

            candidates = []

        exact = [

            c for c in candidates

            if (c.get("name") or "").strip().lower() == requested_name.lower()

        ]

        if exact:

            existing = exact[0]

            log.info(

                "tools.create_account.reused_existing",

                name=requested_name,

                code=existing.get("code"),

            )

            return ToolResult(

                tool_name="create_account",

                success=True,

                data={

                    **existing,

                    "reused_existing": True,

                    "note": (

                        f"An account named '{requested_name}' already exists "

                        f"(code {existing.get('code')}) — it was reused; no "

                        "duplicate ledger was created."

                    ),

                },

            )



    # MISSING-HEAD PREREQUISITE: an explicitly named parent that does not

    # exist yet is CREATED FIRST (a grouping account of the child's type),

    # so "create X under <heading>" never fails on a sparse chart.  An

    # EXISTING parent must MATCH the child's type — an expense must never

    # hang under an asset heading (production 2026-09-30).  No name, an

    # unknown child type, or a type clash -> the parent is ignored and the

    # child is created top-level (a parent is never invented).

    requested_parent = str(kw.pop("parent_account_name", "") or "").strip()

    parent_heading: Optional[Dict[str, Any]] = None

    if requested_parent and not kw.get("parent_account_id"):

        _child_type = str(kw.get("account_type") or "").strip().upper()

        try:

            parent_hits = await account_repo.search_accounts(

                organization_id, query=requested_parent, limit=25

            )

        except Exception as exc:  # noqa: BLE001 — search is best-effort

            log.warning(

                "tools.create_account.parent_search_failed",

                error=str(exc)[:200],

            )

            parent_hits = []

        _name_row = next(

            (

                row for row in parent_hits or ()

                if str(row.get("name") or "").strip().lower()

                == requested_parent.lower()

            ),

            None,

        )

        if (

            _name_row is not None

            and str(_name_row.get("account_type") or "").upper() == _child_type

        ):

            # Exact-name match of the SAME type — reuse it.

            kw["parent_account_id"] = str(_name_row["id"])

            parent_heading = {

                "id": str(_name_row["id"]),

                "name": _name_row.get("name"),

                "created": False,

            }

        elif (

            _name_row is None

            and _child_type in _NORMAL_BY_TYPE

            and str(kw.get("code") or "").strip()

        ):

            # The heading is absent — create it as a top-level GROUPING

            # account of the child's type (it becomes a heading the moment

            # the child is parented under it), then parent the child.

            _heading_normal = (

                str(kw.get("normal_balance") or "").strip()

                or _NORMAL_BY_TYPE[_child_type]

            )

            _heading = None

            try:

                _heading_code = await account_repo.next_available_code(

                    organization_id, str(kw.get("code") or "").strip()

                )

                _heading = await account_repo.create_account(

                    organization_id=organization_id,

                    code=_heading_code,

                    name=requested_parent,

                    account_type=_child_type,

                    normal_balance=_heading_normal,

                    description=(

                        "Section heading created automatically for a new "

                        "account."

                    ),

                )

            except Exception as exc:  # noqa: BLE001 — never fatal to the child

                log.warning(

                    "tools.create_account.parent_heading_failed",

                    error=str(exc)[:200],

                )

                _heading = None

            if isinstance(_heading, dict) and _heading.get("id"):

                kw["parent_account_id"] = str(_heading["id"])

                parent_heading = {

                    "id": str(_heading["id"]),

                    "name": _heading.get("name"),

                    "created": True,

                }



    try:
        resolved_parent_code: Optional[str] = None
        if _auto_code and kw.get("parent_account_id"):
            _p_row = await account_repo.get_account(
                organization_id, account_id=uuid.UUID(str(kw["parent_account_id"]))
            )
            if isinstance(_p_row, dict) and _p_row.get("code"):
                resolved_parent_code = str(_p_row["code"]).strip()

        if resolved_parent_code:
            resolved_code = await account_repo.next_hierarchical_child_code(
                organization_id, resolved_parent_code, width=3
            )
        else:
            resolved_code = await account_repo.next_available_code(
                organization_id, requested_code
            )

    except Exception as exc:  # noqa: BLE001 — surfaced to the agent

        return ToolResult(

            tool_name="create_account",

            success=False,

            error=(

                f"Could not resolve a free account code near '{requested_code}': {exc}. "

                "Ask the user which account code series to use."

            ),

        )

    if resolved_code != requested_code:

        log.info(

            "tools.create_account.code_resolved",

            requested=requested_code,

            resolved=resolved_code,

        )

        kw = {**kw, "code": resolved_code}

    data = await account_repo.create_account(organization_id=organization_id, **kw)

    if resolved_code != requested_code:

        data["code_resolved_from"] = requested_code

    if parent_heading is not None:

        # Audit trail: the agent's narrative can state whether the heading

        # was REUSED or CREATED — never silently.

        data["parent_heading"] = parent_heading

    return ToolResult(tool_name="create_account", success=True, data=data)





async def _derive_purchase_nature(

    organization_id: uuid.UUID, kw: Dict[str, Any]

) -> str:

    """``"INVENTORY"`` when the bill's OWN data proves resale stock, else ``""``.



    Two deterministic signals, in order of authority (audit fix — the fast

    path and a minimal model reply may omit ``transaction_nature``):



    1. a line already linked to a ``is_stock_tracked`` catalogue product —

       the catalogue flag IS the user's resale answer (authoritative);

    2. the intent family's OWN wording rules (``derive_nature_from_text`` —

       the exact function the planner applies to the request), limited to

       the INVENTORY outcome: other natures remain the classifier's job.



    Never raises; never guesses: no signal → ``""`` → the caller keeps

    whatever it was given (status quo behaviour).

    """

    # 1. Authoritative product flag.

    for line in kw.get("items") or ():

        if not isinstance(line, dict):

            continue

        pid = line.get("product_id")

        if not pid:

            continue

        try:

            product = await product_service.get(

                organization_id, product_id=uuid.UUID(str(pid))

            )

        except Exception:  # noqa: BLE001 — per line, never fatal

            product = None

        if product and product.get("is_stock_tracked"):

            return "INVENTORY"



    # 2. The family's wording rules over the bill's own text.

    text = " ".join(

        str(x)

        for x in (

            kw.get("notes"),

            *(

                str(l.get("description") or "")

                for l in kw.get("items") or ()

                if isinstance(l, dict)

            ),

        )

        if x

    )

    if not text.strip():

        return ""

    try:

        from app.reasoning import derive_nature_from_text



        for intent in ("create_purchase_bill", "record_purchase"):

            nature = derive_nature_from_text(intent, text)

            if str(nature or "").upper() == "INVENTORY":

                return "INVENTORY"

    except Exception as exc:  # noqa: BLE001 — recovery is best-effort

        log.warning(

            "tools.create_purchase_bill.nature_recovery_failed",

            error=str(exc)[:200],

        )

    return ""





async def _link_products_to_items(

    organization_id: uuid.UUID, items: Optional[List[Dict[str, Any]]]

) -> None:

    """Attach ``product_id`` to SALE lines by catalogue match.



    The perpetual-inventory COGS trigger only values lines that reference a

    product; the sale paths (fast path, model, form) describe the item in

    TEXT and historically never linked it — so revenue posted while Cost of

    Sales was silently skipped (audit finding).  Read-only, best-effort: an

    unmatched line keeps its text and the engine's honest per-line handling

    decides.



    MATCH LADDER (2026-10-20, per-item decrement fix): EXACT case-insensitive

    name first (the safe deterministic floor); then the LLM CATALOGUE ANALYST

    over the fetched candidates — "is this sale line the SAME product as an

    existing stock-tracked entry?" is a semantic judgment, so the model

    decides and only the exact-name floor remains as the disabled/unavailable

    fallback.  A sale worded differently than the purchase ("office chairs"

    vs catalogue "chair") still links to the SAME product and decrements THAT

    item's stock.  Unmatched -> keeps its text; the engine's honest per-line

    handling decides.

    """

    from app.catalogue_matching import exact_name_match, llm_match_catalogue_item
    from app.services import purchase_order_service

    cached_org_products: Optional[List[Dict[str, Any]]] = None

    for item in items or ():

        if not isinstance(item, dict) or item.get("product_id"):

            continue

        name = str(item.get("description") or "").strip()

        if not name:

            continue

        try:

            hits = await product_service.search(

                organization_id, query=name, limit=25

            ) or []

        except Exception as exc:  # noqa: BLE001 — linkage is best-effort

            log.warning(

                "tools.sale.product_link_search_failed",

                error=str(exc)[:200],

            )

            continue

        # Exact-name floor first — the safest link, no model needed.

        chosen = await exact_name_match(name, hits)

        if not (chosen and chosen.get("id")):
            singular = purchase_order_service._singularize_phrase(name)
            if not hits and singular and singular != purchase_order_service._normalize_text(name):
                try:
                    hits = await product_service.search(
                        organization_id, query=singular, limit=25
                    ) or []
                except Exception:
                    hits = []

            tracked = [p for p in hits if p.get("is_stock_tracked")]
            chosen = purchase_order_service._match_catalogue_product_for_line(
                {"description": name}, tracked
            )

            if not (chosen and chosen.get("id")) and not tracked:
                if cached_org_products is None:
                    cached_org_products = await purchase_order_service._load_org_products_safe(organization_id)
                tracked_org = [
                    p for p in cached_org_products
                    if p.get("is_active", True) is not False and p.get("is_stock_tracked")
                ]
                chosen = purchase_order_service._match_catalogue_product_for_line(
                    {"description": name}, tracked_org
                )

        if not (chosen and chosen.get("id")):

            # LLM analyst — only against STOCK-TRACKED candidates, so a sale

            # of a non-stock line never links (and never issues stock).

            tracked = [p for p in hits if p.get("is_stock_tracked")]

            word = await llm_match_catalogue_item(name, tracked)

            if word and word.get("id"):

                chosen = word

                log.info(

                    "tools.sale.product_linked_by_llm_match",

                    description=name, matched=str(word.get("name")),

                    product_code=word.get("product_code"),

                )

        if chosen and chosen.get("id"):

            item["product_id"] = str(chosen["id"])





async def _record_cash_sale(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Trusted cash-sale domain operation.



    The model NEVER assembles this journal manually: the tool resolves the

    Cash and Revenue accounts deterministically from the organisation's

    chart of accounts, delegates journal construction to the accounting

    engine, and auto-validates + auto-posts (same convention as

    create_expense / create_purchase_bill).  Session-level duplicate

    protection lives in the tool router.

    """

    amount = float(kw["amount"])

    transaction_date = kw.get("transaction_date") or date.today().isoformat()

    description = kw.get("description") or f"Cash sale {amount:,.2f}"

    log.info(

        "sale_tool_started",

        organization_id=str(organization_id),

        tool="record_cash_sale",

        amount=amount,

    )



    cash = await accounting_service.resolve_account(

        organization_id, account_name="Cash"

    )

    if not cash:

        cash = await accounting_service.resolve_account(

            organization_id, account_name="Cash Account"

        )

    if not cash:

        assets = await account_repo.get_chart_of_accounts(

            organization_id, account_type="ASSET", limit=5

        )

        cash = assets[0] if assets else None

    # ---- REVENUE ACCOUNT -------------------------------------------------

    # DIRECTIVE: never "the first REVENUE account in the chart".  See

    # app/services/revenue_ledger_service.py — an unresolved revenue stream is

    # a QUESTION for the user, not a coin toss.  The previous fuzzy fallback

    # credited a MOBILE PHONE sale to *Software Development Revenue* purely

    # because that account sorted first in a software house's chart.

    from app.services import revenue_ledger_service



    # A REVIEWED account is authoritative: the user approved a dedicated stream

    # ledger (or named an existing one), so use exactly that account.  Only when

    # nothing was reviewed does the service resolve one deliberately.

    revenue = None
    revenue_source = "reviewed"

    item_desc = None
    if kw.get("items") and isinstance(kw["items"], list) and len(kw["items"]) > 0:
        item_desc = kw["items"][0].get("description")
    if not item_desc:
        item_desc = kw.get("item_description") or kw.get("item")
    if not item_desc or str(item_desc).strip().lower() in ("goods", "service", "item", "items"):
        item_desc = description

    stream = revenue_ledger_service.stream_label(item_desc) or revenue_ledger_service.stream_label(description)

    override_id = kw.get("revenue_account_id")

    if override_id:

        rows = await account_repo.get_chart_of_accounts(

            organization_id, account_type="REVENUE", limit=200

        )

        revenue = next(

            (r for r in (rows or []) if str(r.get("id")) == str(override_id)),

            None,

        )

        if revenue is None:

            return ToolResult(

                tool_name="record_cash_sale",

                success=False,

                error=(

                    "The reviewed revenue account is not present in this "

                    "organisation's chart of accounts. Ask the user which "

                    "revenue account to use."

                ),

            )

    else:

        revenue, stream, revenue_source = (
            await revenue_ledger_service.resolve_revenue_account(
                organization_id, item_desc or description
            )
        )

    if revenue is None:

        if stream:

            ask = (

                "This sale has no dedicated revenue ledger. Ask the user "

                "whether to create a dedicated revenue ledger named "

                f"'{revenue_ledger_service.suggest_ledger_name(stream)}' for "

                f"'{stream}', and which existing revenue account it should "

                "belong under — or which existing revenue account to use "

                "instead. Never choose a revenue account silently."

            )

        else:

            ask = (

                "The item sold was not specific enough to name a revenue "

                "ledger, and the chart has more than one revenue account. "

                "Ask the user which revenue account this sale belongs to."

            )

        log.warning(

            "sale_tool_failed",

            organization_id=str(organization_id),

            tool="record_cash_sale",

            stage="revenue_resolution",

        )

        return ToolResult(

            tool_name="record_cash_sale", success=False, error=ask

        )

    if not cash:

        log.warning(

            "sale_tool_failed",

            organization_id=str(organization_id),

            tool="record_cash_sale",

            stage="cash_resolution",

        )

        return ToolResult(

            tool_name="record_cash_sale",

            success=False,

            error=(

                "Cannot resolve the Cash account in the chart of accounts. "

                "Ask the user which asset account to use."

            ),

        )



    customer_id = kw.get("customer_id")
    if isinstance(customer_id, str) and customer_id.strip():
        customer_id = uuid.UUID(customer_id)
    elif not customer_id and kw.get("customer_name"):
        cname = str(kw["customer_name"]).strip()
        try:
            c_hits = await customer_service.search(organization_id, query=cname, limit=5) or []
            c_exact = next((c for c in c_hits if (c.get("name") or "").strip().lower() == cname.lower()), None)
            if c_exact:
                customer_id = c_exact["id"]
            else:
                c_new = await customer_service.create(organization_id, name=cname)
                customer_id = c_new["id"]
        except Exception:
            customer_id = None

    # Stock-tracked lines the customer actually bought.  PERPETUAL INVENTORY:

    # the SALE triggers cost recognition (Dr Cost of Sales / Cr Inventory) —

    # never the purchase.  Optional: a service-only cash sale carries no items

    # and behaves exactly as before.  AUDIT FIX: link lines to their catalogue

    # product (EXACT name match) first — the COGS engine only values lines

    # carrying product_id, so an unlinked line posted revenue with NO cost.

    items = kw.get("items") or None

    if not items and (kw.get("product_id") or kw.get("quantity") or kw.get("item_description")):

        raw_qty = kw.get("quantity") or 1.0

        try:

            quantity = float(raw_qty) if raw_qty is not None else 1.0

        except (TypeError, ValueError):

            quantity = 1.0

        if quantity <= 0:

            quantity = 1.0

        item_desc = str(kw.get("item_description") or description)

        items = [{

            "description": item_desc,

            "quantity": quantity,

            "unit_price": round(amount / quantity, 2),

            "product_id": kw.get("product_id"),

        }]

    if items:

        try:

            await _link_products_to_items(organization_id, items)

        except Exception as exc:  # noqa: BLE001 — never block the sale

            log.warning("tools.record_cash_sale.product_link_failed",

                        error=str(exc)[:200])

    try:
        from app.services.purchase_order_service import format_items_summary

        cs_sum = format_items_summary(items)
        cust_label = str(kw.get("customer_name") or "").strip()
        if cs_sum and (description.startswith("Cash sale") or description == "Cash sale"):
            description = f"Cash sale — {cs_sum}" + (f" ({cust_label})" if cust_label else "")
    except Exception:
        pass

    result = await record_cash_sale(

        organization_id=organization_id,

        cash_account_id=uuid.UUID(str(cash["id"])),

        revenue_account_id=uuid.UUID(str(revenue["id"])),

        amount=amount,

        transaction_date=transaction_date,

        description=description,

        customer_id=(

            uuid.UUID(str(customer_id)) if customer_id else None

        ),

        items=items,

        tax_pricing_mode=kw.get("tax_pricing_mode"),

        tax_rate_percent=kw.get("tax_rate_percent"),

        tax_amount=kw.get("tax_amount"),

    )

    # Auto-validate + auto-post — same convention as the other trusted

    # document tools (deterministic backend calls, never an LLM decision).

    # NOTE: record_cash_sale returns prepare_journal's dict directly:

    # {"entry": <row>, "lines": [...], "total_debit", "total_credit"} —

    # the row is at result["entry"], NOT nested one level deeper.

    entry = result.get("entry") or {}

    if entry.get("id"):

        try:

            entry_id = uuid.UUID(entry["id"])

            await accounting_service.validate_journal(entry_id=entry_id)

            await accounting_service.post_journal(entry_id=entry_id)

            result["journal_posted"] = True

        except Exception as exc:  # noqa: BLE001 — never fake success

            log.warning(

                "tools.record_cash_sale.post_journal_failed",

                entry_id=str(entry.get("id")),

                error=str(exc)[:300],

            )

            result["journal_posted"] = False

            result["journal_warning"] = f"Journal prepared but posting failed: {exc}"

    # PERPETUAL INVENTORY: a posted CASH SALE also triggers cost recognition

    # — the same Dr Cost of Sales / Cr Inventory entry the invoice path

    # prepares, derived from the stock-tracked lines (if any).  A pure

    # service cash sale passes no items and simply has no COGS.  Any failure

    # is a warning; the revenue entry already stands (C4).

    if result.get("journal_posted"):

        cogs_items = items or kw.get("items") or []

        if cogs_items:

            cogs = await prepare_cogs_for_items(

                organization_id,

                items=cogs_items,

                transaction_date=transaction_date,

                description=description,

            )

            result.update(cogs)

            await _post_cogs_and_issue_stock(

                organization_id,

                result,

                source_type="cash_sale",

                movement_date=transaction_date,

                description=description,

                source_id=(

                    uuid.UUID(entry["id"]) if entry.get("id") else None

                ),

            )

    result["cash_account"] = cash.get("name")

    result["revenue_account"] = revenue.get("name")

    # Audit trail: HOW the revenue account was chosen (stream / only-one), so a

    # reviewer can see it was resolved deliberately rather than by sort order.

    result["revenue_account_source"] = revenue_source

    if stream:

        result["revenue_stream"] = stream



    log.info(

        "sale_tool_succeeded",

        organization_id=str(organization_id),

        tool="record_cash_sale",

        journal_posted=bool(result.get("journal_posted")),

        revenue_account_id=str(revenue.get("id")),

        reviewed=bool(kw.get("revenue_account_id")),

    )

    return ToolResult(tool_name="record_cash_sale", success=True, data=result)



# ===================================================================

# CASH PURCHASE TOOL (2026-10-20)

# ===================================================================

async def _record_cash_purchase(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Trusted cash-purchase domain operation — NO bill, NO payable.



    A CASH purchase is settled the moment it happens, so it is a DIRECT

    two-line journal, never a supplier invoice:

        Dr  Inventory (resale stock) / fixed-asset / expense  — the debit

        Cr  Cash or Bank                                      — the money out

    The old path created a purchase BILL row then marked it PAID (a phantom

    payable document).  Here NO `purchase_bills` row is written and no

    Accounts-Payable ledger is touched.



    * CASH LEDGER — resolved by NAME and CREATED on demand when the chart has

      none (``ensure_cash_account``): the credit lands on a real Cash/Bank

      asset, never silently on "first ASSET" (= Accounts Receivable).

      Creation is disclosed as ``cash_account_created``.

    * DEBIT LEDGER — same ladder as the bill path: INVENTORY debits the

      Inventory valuation account (created on demand) and syncs the catalogue

      + receives stock UNITS (settlement-agnostic: cash AND credit track

      units); otherwise a validated asset/expense hint or the generic default.

    * auto-validates + auto-posts the journal (deterministic, never LLM).

    """

    amount = float(kw.get("amount") or 0)

    if amount <= 0:

        return ToolResult(

            tool_name="record_cash_purchase", success=False,

            error="A cash purchase needs a positive amount.",

        )

    transaction_date = kw.get("transaction_date") or date.today().isoformat()

    description = kw.get("description") or f"Cash purchase {amount:,.2f}"

    transaction_nature = str(kw.get("transaction_nature") or "").strip()

    is_inventory = transaction_nature.upper() == "INVENTORY"



    from app import accounting_engine as _engine



    # ---- DEBIT LEDGER -----------------------------------------------------
    raw_account_hint = kw.get("account_id")
    account_hint = None
    if isinstance(raw_account_hint, dict):
        account_hint = raw_account_hint
    elif raw_account_hint:
        hint_uuid = _safe_account_hint(raw_account_hint)
        if hint_uuid:
            try:
                from app.repositories import account_repository as _a_repo
                account_hint = await _a_repo.get_account(organization_id, account_id=hint_uuid)
            except Exception:
                account_hint = None
        elif isinstance(raw_account_hint, str) and raw_account_hint.strip():
            try:
                from app.repositories import account_repository as _a_repo
                account_hint = await _a_repo.get_account_by_code(organization_id, code=raw_account_hint.strip())
            except Exception:
                account_hint = None

    inventory_ledger = None
    if is_inventory:
        try:
            inventory_ledger = await _engine.ensure_inventory_account(
                organization_id, hint_account=account_hint
            )
        except Exception as exc:  # noqa: BLE001 — lookup failure ≠ absence
            log.warning(
                "tools.record_cash_purchase.inventory_resolve_failed",
                error=str(exc)[:200],
            )
            inventory_ledger = None
        if not inventory_ledger:
            return ToolResult(
                tool_name="record_cash_purchase", success=False,
                error=(
                    "INVENTORY cash purchase refused: no postable 'Inventory' "
                    "ASSET ledger exists and one could not be created. NOTHING "
                    "was recorded. Create an Inventory asset account, then "
                    "repeat the purchase."
                ),
            )
        debit_account = inventory_ledger
    else:
        debit_account = None
        if account_hint and isinstance(account_hint, dict) and account_hint.get("account_type") in ("EXPENSE", "ASSET"):
            debit_account = account_hint

        if not debit_account:

            try:

                debit_account = await _engine._resolve_default_account(

                    organization_id, "EXPENSE"

                )

            except Exception:  # noqa: BLE001

                debit_account = None

        if not debit_account:

            return ToolResult(

                tool_name="record_cash_purchase", success=False,

                error=(

                    "Cannot resolve the debit account (expense/asset) for this "

                    "cash purchase. Ask the user which account to debit, then "

                    "repeat it."

                ),

            )



    # ---- SETTLEMENT LEDGER (Cash vs Bank, resolved & created when missing) --

    _pm_hint = str(
        kw.get("payment_method")
        or kw.get("payment_type")
        or kw.get("payment_channel")
        or "CASH"
    ).strip().upper()
    _is_bank_pm = _pm_hint in ("BANK", "BANK_TRANSFER", "BANK TRANSFER", "CHEQUE", "CHECK", "CARD", "WIRE", "ONLINE")

    cash_account = None
    if _is_bank_pm:
        ensured_bank = await _engine.ensure_bank_account(organization_id, bank_name=kw.get("bank_name"))
        if ensured_bank and ensured_bank.get("gl_account_id"):
            cash_account = {"id": ensured_bank["gl_account_id"], "name": ensured_bank.get("account_name") or "Bank"}
    if not cash_account:
        cash_account = await ensure_cash_account(organization_id)

    if not cash_account:

        return ToolResult(

            tool_name="record_cash_purchase", success=False,

            error=(

                "Cannot resolve (or create) a Cash/Bank asset ledger for this "

                "cash purchase. Ask the user which asset account holds cash, "

                "then repeat it."

            ),

        )



    # ---- JOURNAL: Dr debit / Cr Bank or Cash (and optional Sec 153 WHT) ----

    _wht_rate = float(kw.get("wht_rate_percent") or 0.0)
    _wht_amt = float(kw.get("wht_amount") or 0.0)
    if _wht_amt <= 0 and _wht_rate > 0:
        _wht_amt = round(amount * (_wht_rate / 100.0), 2)

    try:
        if _wht_amt > 0 and _wht_amt < amount:
            from app.services import accounting_service, llm_coa_reviewer

            wht_map = await llm_coa_reviewer.review_and_resolve_accounts(
                organization_id,
                context=f"Section 153 WHT Payable on purchase '{description}' amount={amount} wht={_wht_amt}",
                roles=[{
                    "role": "wht_payable",
                    "account_type": "LIABILITY",
                    "description": "Section 153 Withholding Tax Payable deducted at source",
                    "preferred_codes": ("2250", "2120"),
                    "name_keywords": ("wht", "withholding"),
                    "default_create": {
                        "code": "2250",
                        "name": "WHT Payable u/s 153",
                        "account_type": "LIABILITY",
                        "normal_balance": "CREDIT",
                        "parent_code": "2100",
                    },
                }],
            )
            wht_acct = wht_map["wht_payable"]
            net_paid = round(amount - _wht_amt, 2)
            prepared = await accounting_service.prepare_journal(
                organization_id=organization_id,
                transaction_date=transaction_date,
                description=description,
                lines=[
                    {"account_id": str(debit_account["id"]), "description": description, "debit": amount, "credit": 0.0},
                    {"account_id": str(cash_account["id"]), "description": f"Net payment ({_pm_hint}) - {description}", "debit": 0.0, "credit": net_paid},
                    {"account_id": str(wht_acct["id"]), "description": f"Sec 153 WHT ({_wht_rate or round(_wht_amt * 100 / amount, 2)}%) - {description}", "debit": 0.0, "credit": _wht_amt},
                ],
                source_type="CASH_PURCHASE",
            )
        else:
            prepared = await record_cash_purchase(

                organization_id=organization_id,

                asset_account_id=uuid.UUID(str(debit_account["id"])),

                cash_account_id=uuid.UUID(str(cash_account["id"])),

                amount=amount,

                transaction_date=transaction_date,

                description=description,

            )

    except Exception as exc:  # noqa: BLE001 — never crash the turn

        log.warning(

            "tools.record_cash_purchase.prepare_failed", error=str(exc)[:300]

        )

        return ToolResult(

            tool_name="record_cash_purchase", success=False,

            error=f"Could not prepare the cash-purchase journal: {exc}",

        )



    result: Dict[str, Any] = dict(prepared)

    entry = prepared.get("entry") or {}

    if entry.get("id"):

        try:

            entry_id = uuid.UUID(entry["id"])

            await accounting_service.validate_journal(entry_id=entry_id)

            await accounting_service.post_journal(entry_id=entry_id)

            result["journal_posted"] = True

        except Exception as exc:  # noqa: BLE001 — never fake success

            log.warning(

                "tools.record_cash_purchase.post_journal_failed",

                entry_id=str(entry.get("id")), error=str(exc)[:300],

            )

            result["journal_posted"] = False

            result["journal_warning"] = (

                f"Journal prepared but posting failed: {exc}"

            )



    result["debit_account"] = debit_account.get("name")

    result["cash_account"] = cash_account.get("name")

    if cash_account.get("cash_account_created"):

        # HONEST WRITE DISCLOSURE: the Cash ledger creation WAS a database

        # write — reported, never disguised as a read.

        result["cash_account_created"] = True

    result["transaction_nature"] = (

        "INVENTORY" if is_inventory

        else (transaction_nature or debit_account.get("account_type"))

    )



    # ---- PERPETUAL INVENTORY: catalogue sync + stock receipt --------------

    # Settlement-agnostic (cash AND credit both receive units).  Only after a
    # posted journal — an unposted journal never moved value into Inventory,
    # so the quantity ledger must not move either.
    items_to_sync = list(kw.get("items") or [])
    if not items_to_sync and (kw.get("item_description") or kw.get("description")):
        desc = str(kw.get("item_description") or kw.get("description")).strip()
        for _pfx in ("cash purchase — ", "bank purchase: ", "cash purchase: ", "bank purchase", "cash purchase"):
            if desc.lower().startswith(_pfx):
                desc = desc[len(_pfx):].strip()
                break
        if " from " in desc:
            desc = desc.split(" from ")[0].strip()
        if desc:
            qty = float(kw.get("quantity") or kw.get("item_quantity") or 1.0)
            unit_price = amount / qty if qty > 0 else amount
            items_to_sync = [{
                "description": desc,
                "quantity": qty,
                "unit_price": unit_price,
            }]

    if is_inventory and result.get("journal_posted") and items_to_sync:

        stock_warnings: list = []

        received: list = []

        synced_items: list = []

        for raw in items_to_sync:

            item = dict(raw)

            if not item.get("product_id") and item.get("description"):

                try:

                    product = await inventory_service.find_or_create_catalogue_product(

                        organization_id,

                        name=str(item["description"]),

                        quantity=float(item.get("quantity") or 0),

                        unit_cost=float(item.get("unit_price") or 0),

                    )

                except Exception as exc:  # noqa: BLE001 — never fatal

                    product = None

                    log.warning(

                        "tools.record_cash_purchase.catalogue_sync_failed",

                        error=str(exc)[:200],

                    )

                if product and product.get("id"):

                    item["product_id"] = str(product["id"])

                else:

                    stock_warnings.append(

                        f"Catalogue sync failed for '{item.get('description')}' "

                        "— the stock ledger cannot track this line."

                    )

            pid = item.get("product_id")

            if pid:

                try:

                    qty = float(item.get("quantity") or 0)

                    gross = qty * float(item.get("unit_price") or 0)

                    discount = float(item.get("discount_amount") or 0)

                    unit_cost = (gross - discount) / qty if qty else 0.0

                    movement = await inventory_service.receive_stock(

                        organization_id,

                        product_id=uuid.UUID(str(pid)),

                        quantity=qty,

                        unit_cost=round(unit_cost, 4),

                        source_type="cash_purchase",

                        source_id=(

                            uuid.UUID(str(entry["id"])) if entry.get("id") else None

                        ),

                        movement_date=transaction_date,

                        description=item.get("description"),

                    )

                    try:
                        from app.database import fetch_one as _wh_fetch_one
                        from app.services import warehouse_service as _wh_svc
                        from decimal import Decimal as _WhDec

                        _def_wh = await _wh_fetch_one(
                            "warehouses",
                            filters={"organization_id": str(organization_id), "is_default": True, "is_active": True},
                        )
                        if _def_wh and _def_wh.get("id") and qty > 0:
                            await _wh_svc.adjust_warehouse_stock(
                                organization_id,
                                warehouse_id=uuid.UUID(str(_def_wh["id"])),
                                product_id=uuid.UUID(str(pid)),
                                delta_quantity=_WhDec(str(qty)),
                            )
                    except Exception:
                        pass

                    received.append({

                        "product_id": str(pid),

                        "quantity": qty,

                        "unit_cost": round(unit_cost, 4),

                        "movement_id": str(movement.get("id")),

                    })

                except Exception as exc:  # noqa: BLE001 — never fatal

                    stock_warnings.append(

                        f"Stock receipt failed for line "

                        f"'{item.get('description')}': {exc}"

                    )

            synced_items.append(item)

        result["items"] = synced_items

        if received:

            result["stock_received"] = received

        if stock_warnings:

            result["stock_warning"] = " ".join(stock_warnings)



    log.info(

        "cash_purchase_tool_succeeded",

        organization_id=str(organization_id),

        journal_posted=bool(result.get("journal_posted")),

        debit_account=str(debit_account.get("name")),

        cash_account=str(cash_account.get("name")),

        cash_account_created=bool(cash_account.get("cash_account_created")),

    )

    return ToolResult(tool_name="record_cash_purchase", success=True, data=result)



# ===================================================================

# INVOICE TOOLS

# ===================================================================



async def _create_invoice(organization_id: uuid.UUID, **kw) -> ToolResult:

    if "customer_id" in kw and isinstance(kw["customer_id"], str):
        kw["customer_id"] = uuid.UUID(kw["customer_id"])
    elif "customer_id" not in kw and kw.get("customer_name"):
        cname = str(kw.pop("customer_name")).strip()
        found = await customer_service.search(organization_id, query=cname, limit=1)
        if found:
            kw["customer_id"] = uuid.UUID(str(found[0]["id"]))
        else:
            created = await customer_service.create(organization_id, name=cname)
            kw["customer_id"] = uuid.UUID(str(created["id"]))

    desc = kw.pop("item_description", None) or kw.pop("description", None) or "Sales"
    amount = kw.pop("amount", None)
    raw_qty = kw.pop("quantity", None)
    if not kw.get("items") and (kw.get("total") or amount):
        tot = float(kw.get("total") or amount or 0.0)
        try:
            qty_v = float(raw_qty) if raw_qty is not None and float(raw_qty) > 0 else 1.0
        except (TypeError, ValueError):
            qty_v = 1.0
        kw["items"] = [{"description": desc, "quantity": qty_v, "unit_price": round(tot / qty_v, 2), "total": tot}]
        kw["total"] = tot
        kw["subtotal"] = tot

    # PERPETUAL INVENTORY (audit fix): link every sale line to its catalogue

    # product (EXACT name match) BEFORE persistence — the COGS trigger only

    # values lines carrying product_id, and the atomic posting RPC persists

    # the same payload, so journal + lines + stock issue all see the link.

    if kw.get("items"):

        try:

            await _link_products_to_items(organization_id, kw["items"])

        except Exception as exc:  # noqa: BLE001 — never block the revenue doc

            log.warning("tools.create_invoice.product_link_failed",

                        error=str(exc)[:200])

    tax_pricing_mode = kw.pop("tax_pricing_mode", None)
    tax_rate_percent = kw.pop("tax_rate_percent", None)
    tax_amount = kw.pop("tax_amount", None)
    rev_account_hint = _safe_account_hint(kw.pop("revenue_account_id", None))

    valid_inv_keys = {
        "customer_id", "invoice_date", "due_date", "currency_code",
        "subtotal", "tax_total", "discount_total", "total",
        "payment_terms_days", "project_id", "quotation_id", "notes",
        "terms", "items", "created_by",
    }
    service_kw = {k: v for k, v in kw.items() if k in valid_inv_keys}
    data = await invoice_service.create_invoice(organization_id=organization_id, **service_kw)
    if rev_account_hint is not None:
        data["revenue_account_id"] = str(rev_account_hint)
    if tax_pricing_mode is not None:
        data["tax_pricing_mode"] = tax_pricing_mode
    if tax_rate_percent is not None:
        data["tax_rate_percent"] = tax_rate_percent
    if tax_amount is not None:
        data["tax_amount"] = tax_amount

    # C3+C4: Atomic document + journal creation

    amount = float(data.get("total", 0))

    if amount > 0:
        inv_desc = f"Invoice {data.get('invoice_number', data.get('id', ''))}"
        try:
            from app.services.purchase_order_service import format_items_summary

            inv_items_summary = format_items_summary(kw.get("items") or data.get("items"))
            cust_label = ""
            if kw.get("customer_id"):
                cust_row = await customer_service.get(organization_id, customer_id=uuid.UUID(str(kw["customer_id"])))
                cust_label = str((cust_row or {}).get("name") or "").strip()
            parts = [p for p in (inv_items_summary, f"({cust_label})" if cust_label else None) if p]
            if parts:
                inv_desc = f"{inv_desc} — {' '.join(parts)}"
        except Exception:
            pass

        journal_result = await auto_journal(

            organization_id=organization_id,

            document_type="invoice",

            document=data,

            amount=amount,

            transaction_date=data.get("invoice_date", ""),

            description=inv_desc,

            customer_id=kw.get("customer_id"),

            project_id=kw.get("project_id"),

            account_hint_id=rev_account_hint,

        )

        data.update(journal_result)

        # Auto-validate + auto-post the invoice journal — same convention as

        # create_purchase_bill / payment_service / create_expense: a recorded

        # invoice is a real receivable event; the ledger must reflect it

        # immediately instead of leaving a DRAFT journal behind (a recorded

        # invoice must never leave a DRAFT journal). Deterministic backend

        # calls — never an LLM decision.

        prepared = journal_result.get("journal_entry") or {}

        entry = prepared.get("entry") or {}

        if entry.get("id"):

            try:

                entry_id = uuid.UUID(entry["id"])

                await accounting_service.validate_journal(entry_id=entry_id)

                await accounting_service.post_journal(entry_id=entry_id)

                # Source-tie the journal back to the invoice row and leave

                # DRAFT — mirrors quotation_service.convert_quotation. A

                # posted invoice journal is a real receivable event: the

                # invoice must carry journal_entry_id and sit in ISSUED so

                # v_open_receivables / v_customer_aging reflect it (they

                # filter out DRAFT): a POSTED journal with the invoice left

                # DRAFT and a NULL journal_entry_id would show a receivable

                # in the ledger that the aging views hide.

                from app.repositories import invoice_repository as inv_repo

                await inv_repo.link_journal_to_invoice(

                    invoice_id=uuid.UUID(str(data["id"])),

                    journal_entry_id=entry_id,

                )

                await inv_repo.mark_issued(

                    invoice_id=uuid.UUID(str(data["id"]))

                )

                data["journal_entry_id"] = str(entry_id)

                data["status"] = "ISSUED"

                data["journal_posted"] = True

            except Exception as exc:  # noqa: BLE001 — never fake success

                log.warning(

                    "tools.create_invoice.post_journal_failed",

                    entry_id=str(entry.get("id")),

                    error=str(exc)[:300],

                )

                data["journal_posted"] = False

                data["journal_warning"] = (

                    f"Journal prepared but posting failed: {exc}"

                )

        if data.get("journal_posted"):

            # PERPETUAL INVENTORY: the posted sale triggers cost recognition

            # (the engine prepared the COGS journal inside auto_journal from

            # the stock-tracked lines) — post it and issue the stock.

            await _post_cogs_and_issue_stock(

                organization_id,

                data,

                source_type="invoice",

                movement_date=data.get("invoice_date"),

                description=inv_desc,

            )

    return ToolResult(tool_name="create_invoice", success=True, data=data)



async def _get_invoice(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Fetch by id OR by the human number (the only form a user speaks).



    "invoice no.12" / "INV-000011" resolve read-only, org-scoped, EXACT-match

    (invoice_repository.get_invoice_by_number) — never a fuzzy guess; a miss

    returns a named question the model can act on instead of the KeyError

    this handler used to raise on a number-keyed call (no by-number reader

    existed — the gap that killed the production credit-note turns).

    """

    invoice_id = kw.get("invoice_id")

    # REFERENCE-SHAPED ID (2026-10-19): models pass the document NUMBER in

    # the id field ("INV-000014") — the uuid coercion below then died with

    # "badly formed hexadecimal UUID string" (read-only, but the lookup

    # evidence was lost).  A non-uuid id is resolved AS the number here.

    if invoice_id:

        try:

            uuid.UUID(str(invoice_id))

        except (ValueError, TypeError):

            kw["invoice_number"] = kw.get("invoice_number") or str(invoice_id)

            invoice_id = None

    if not invoice_id:

        number = str(kw.get("invoice_number") or "").strip()

        if not number:

            return ToolResult(

                tool_name="get_invoice",

                success=False,

                error="get_invoice needs invoice_id or invoice_number.",

            )

        from app.repositories import invoice_repository



        row = await invoice_repository.get_invoice_by_number(

            organization_id, invoice_number=number

        )

        if not row:

            # Wire the BOOKS into the retry without rendering anything into

            # prompts: name the closest REFERENCE candidates (org-scoped,

            # newest invoices) so the model — or its clarifying question —

            # can carry a REAL number the user will recognise ("no.12" ->

            # did you mean INV-000011?).  Numbers + minimal identity only;

            # the invoice itself only ever arrives as a get_invoice RESULT.

            try:

                from app.repositories import invoice_repository



                recent = await invoice_repository.list_invoices(

                    organization_id, limit=5

                )

            except Exception:  # noqa: BLE001 — candidates are best-effort

                recent = []

            candidates = "; ".join(

                f"{r.get('invoice_number')} ({r.get('invoice_date')}, {r.get('total')})"

                for r in (recent or []) if r.get("invoice_number")

            )

            suffix = (

                f"  Recent invoices in your books: {candidates} — use the "

                "exact number (e.g. INV-000011) or ask the user which "

                "invoice they mean; never invent an invoice id."

                if candidates else

                " Check the number (e.g. INV-000011) or read the customer "

                "ledger first; never invent an invoice id."

            )

            return ToolResult(

                tool_name="get_invoice",

                success=False,

                error=f"No invoice numbered {number!r} exists in your books. {suffix}",

            )

        invoice_id = str(row["id"])

    data = await invoice_service.get_invoice(organization_id, invoice_id=uuid.UUID(str(invoice_id)))

    return ToolResult(tool_name="get_invoice", success=True, data=data)



# ===================================================================

# PURCHASE TOOLS

# ===================================================================



def _safe_account_hint(value: Any) -> Optional[uuid.UUID]:

    """Parse an optional account hint (account_id) from tool arguments."""

    if not value:

        return None

    try:

        return uuid.UUID(str(value))

    except (ValueError, TypeError, AttributeError):

        return None





async def _post_cogs_and_issue_stock(

    organization_id: uuid.UUID,

    data: Dict[str, Any],

    *,

    source_type: str,

    movement_date: Optional[str] = None,

    description: str = "",

    source_id: Optional[uuid.UUID] = None,

) -> None:

    """Post the prepared Cost-of-Sales journal, then issue the stock.



    ORDER MATTERS (skeptical by design): stock leaves the ledger only when

    the COGS journal actually POSTED — a prepared-but-unposted journal never

    hit the GL, so the quantity ledger must not move either (GL/ledger

    divergence is the one failure a perpetual system cannot survive).

    Every failure becomes an honest key on *data*; never raises.

    """

    cogs_prepared = data.get("cogs_entry") or {}

    cogs_entry = cogs_prepared.get("entry") or {}

    if cogs_entry.get("id"):

        try:

            cogs_id = uuid.UUID(cogs_entry["id"])

            await accounting_service.validate_journal(entry_id=cogs_id)

            await accounting_service.post_journal(entry_id=cogs_id)

            data["cogs_journal_posted"] = True

            data["cogs_journal_entry_id"] = str(cogs_id)

        except Exception as exc:  # noqa: BLE001 — never fake success

            log.warning(

                "tools.sale.cogs_post_failed",

                entry_id=str(cogs_entry.get("id")),

                error=str(exc)[:300],

            )

            data["cogs_journal_posted"] = False

            data["cogs_warning"] = (

                "The revenue entry posted, but the Cost-of-Sales journal "

                f"could NOT be posted: {exc}. Inventory was NOT relieved — "

                "record the cost recognition after fixing the accounts."

            )

            return  # NO stock issue for an unposted COGS journal

    else:

        # LIVE-CAUGHT (E2E 2026-10-13): valuations exist but NO journal was

        # ever prepared (chart lacked the Cost of Sales head and creation

        # failed).  Issuing stock here would move the quantity ledger

        # WITHOUT moving value in the GL — the divergence a perpetual system

        # cannot survive.  Block the issue; keep prepare's honest warning.

        if data.get("cogs_lines"):

            data["cogs_journal_posted"] = False

            data.setdefault(

                "cogs_warning",

                "The Cost-of-Sales journal was never prepared — inventory "

                "was NOT relieved (no GL/ledger divergence).",

            )

        return



    failed_lines: list = []

    doc_source_id = (

        source_id

        or (uuid.UUID(str(data["id"])) if data.get("id") else None)

    )

    for line in data.get("cogs_lines") or ():

        try:

            await inventory_service.issue_stock(

                organization_id,

                product_id=uuid.UUID(str(line["product_id"])),

                quantity=float(line["quantity"]),

                unit_cost=float(line["unit_cost"]),

                source_type=source_type,

                source_id=doc_source_id,

                movement_date=movement_date,

                description=description or None,

            )

        except Exception as exc:  # noqa: BLE001 — per line, never fatal

            failed_lines.append(str(exc))

    if failed_lines:

        data["cogs_warning"] = " ".join(failed_lines)





async def _create_purchase_bill(organization_id: uuid.UUID, **kw) -> ToolResult:

    # Arguments the HANDLER consumes (declared as extra contract arguments):

    #   account_id         — journal hint, validated by the accounting engine;

    #   transaction_nature — INVENTORY routes the debit to the Inventory

    #                        valuation account (perpetual inventory) and

    #                        triggers catalogue + stock-ledger sync;

    #   payment_method     — CASH credits Bank/Cash directly at creation

    #                        (the bill is then marked PAID so a later

    #                        supplier payment can never double-credit cash).

    account_hint = _safe_account_hint(kw.pop("account_id", None))

    transaction_nature = str(kw.pop("transaction_nature", "") or "").strip()

    payment_method = str(kw.pop("payment_method", "") or "").strip()

    # DETERMINISTIC NATURE RECOVERY (audit finding): the fast path and a

    # minimal model reply may omit transaction_nature.  Without it the

    # engine falls to the expense default and the catalogue/stock sync is

    # skipped — the exact "purchase silently polluted the P&L" failure the

    # perpetual-inventory requirement forbids.  Derive INVENTORY from the

    # bill's OWN data (authoritative stock-tracked product link, else the

    # intent family's resale/stock wording rules — planner parity).

    if not transaction_nature:

        transaction_nature = await _derive_purchase_nature(organization_id, kw)

        if transaction_nature:

            log.info(

                "tools.create_purchase_bill.nature_recovered",

                transaction_nature=transaction_nature,

                bill_number=kw.get("bill_number"),

            )

    is_inventory = transaction_nature.upper() == "INVENTORY"



    catalogue_notes: list = []

    if is_inventory and kw.get("items"):

        # PERPETUAL INVENTORY: the purchase simultaneously creates/finds the

        # catalogue product (SKU, Inventory category, cost) and links the

        # bill line to it — the stock ledger and the COGS trigger both hang

        # off this product_id.  Failures are warnings, never blockers.

        synced_items = []

        for raw in kw["items"]:

            item = dict(raw)

            if not item.get("product_id") and item.get("description"):

                product = await inventory_service.find_or_create_catalogue_product(

                    organization_id,

                    name=str(item["description"]),

                    quantity=float(item.get("quantity") or 0),

                    unit_cost=float(item.get("unit_price") or 0),

                )

                if product and product.get("id"):

                    item["product_id"] = str(product["id"])

                    if product.get("reused"):

                        catalogue_notes.append(

                            f"Reused catalogue product '{product.get('name')}' "

                            f"({product.get('product_code')})."

                        )

                    else:

                        catalogue_notes.append(

                            f"Created catalogue product '{product.get('name')}' "

                            f"with SKU {product.get('product_code')}."

                        )

                else:

                    catalogue_notes.append(

                        f"Catalogue sync failed for '{item.get('description')}' "

                        "— the product was NOT created; the stock ledger "

                        "cannot track this line."

                    )

            synced_items.append(item)

        kw["items"] = synced_items



    # ★ INVARIANT PRE-WRITE (production 2026-10-18, session a2af6ba1): an

    # INVENTORY-classified purchase must be ABLE to debit the Inventory

    # valuation ledger.  Resolve that ledger BEFORE any bill/journal/stock

    # write, in three honest steps:

    #   1. RESOLVE (read-only) — the genuine zero-writes path;

    #   2. if the chart lacks the ledger, CREATE it as an EXPLICIT, separate

    #      operation — the result reports inventory_account_created=true

    #      (a database write is never disguised as a read);

    #   3. still nothing → fail BEFORE the bill exists: no bill, no journal,

    #      no stock movement, nothing to roll back.

    inventory_ledger = None

    inventory_account_created = False

    if is_inventory:

        from app import accounting_engine as _engine



        try:

            inventory_ledger = await _engine.resolve_inventory_account(

                organization_id

            )

        except Exception as exc:  # noqa: BLE001 — lookup failure ≠ absence

            log.warning(

                "tools.create_purchase_bill.inventory_resolve_failed",

                error=str(exc)[:200],

            )

            inventory_ledger = None

        if not inventory_ledger:

            try:

                inventory_ledger = await _engine.ensure_inventory_account(

                    organization_id

                )

                inventory_account_created = inventory_ledger is not None

            except Exception as exc:  # noqa: BLE001

                log.warning(

                    "tools.create_purchase_bill.inventory_ensure_failed",

                    error=str(exc)[:200],

                )

                inventory_ledger = None

        if not inventory_ledger:

            return ToolResult(

                tool_name="create_purchase_bill",

                success=False,

                error=(

                    "INVENTORY purchase refused: the chart of accounts has no "

                    "postable 'Inventory' ASSET ledger and one could not be "

                    "created. NOTHING was recorded — no bill, no journal, no "

                    "stock movement. Create an Inventory asset account, then "

                    "repeat the purchase."

                ),

            )



    bill_ref = kw.pop("bill_number", None)
    if bill_ref and not kw.get("supplier_invoice_ref"):
        kw["supplier_invoice_ref"] = bill_ref
    valid_bill_keys = {
        "supplier_id", "bill_date", "due_date", "currency_code",
        "subtotal", "tax_total", "discount_total", "total",
        "payment_terms_days", "supplier_invoice_ref", "notes",
        "items", "created_by",
    }
    bill_kw = {k: v for k, v in kw.items() if k in valid_bill_keys}
    data = await purchase_service.create_purchase_bill(organization_id=organization_id, **bill_kw)

    # C3+C4: Atomic document + journal creation

    amount = float(data.get("total", 0))

    if catalogue_notes:

        data["catalogue_notes"] = catalogue_notes

    if inventory_account_created:

        # HONEST WRITE DISCLOSURE: the Inventory ledger creation above WAS a

        # database write — it is reported, never disguised as a read.

        data["inventory_account_created"] = True

    if amount > 0:
        bill_desc = f"Purchase bill {data.get('bill_number', data.get('id', ''))}"
        try:
            from app.services.purchase_order_service import format_items_summary

            b_items_summary = format_items_summary(kw.get("items") or data.get("items"))
            sup_label = ""
            if kw.get("supplier_id"):
                sup_row = await supplier_service.get(organization_id, supplier_id=uuid.UUID(str(kw["supplier_id"])))
                sup_label = str((sup_row or {}).get("name") or "").strip()
            parts = [p for p in (b_items_summary, f"({sup_label})" if sup_label else None) if p]
            if parts:
                bill_desc = f"{bill_desc} — {' '.join(parts)}"
        except Exception:
            pass

        journal_result = await auto_journal(

            organization_id=organization_id,

            document_type="purchase_bill",

            document=data,

            amount=amount,

            transaction_date=data.get("bill_date", ""),

            description=bill_desc,

            supplier_id=kw.get("supplier_id"),

            account_hint_id=account_hint,

            transaction_nature=transaction_nature or None,

            payment_method=payment_method or None,

        )

        data.update(journal_result)

        # Auto-validate + auto-post the bill journal — same convention as

        # payment_service (receipts/payments) and create_expense: a recorded

        # bill is a real payable event; the ledger must reflect it

        # immediately instead of leaving a DRAFT journal that verification

        # would still call "balanced → VERIFIED". Deterministic backend

        # calls — never an LLM decision.

        # prepare_journal returns {"entry": <row>, "lines": [...]} — DB contract first.

        prepared = journal_result.get("journal_entry") or {}

        entry = prepared.get("entry") or {}

        if entry.get("id") and is_inventory:

            # ★ POSTING INVARIANT (fail closed) — verify the ACTUAL debit line

            # of the PREPARED entry.  An INVENTORY-classified purchase may

            # NEVER become a posted operating expense because metadata was

            # lost somewhere upstream: if the debit is not the Inventory

            # valuation ledger, this entry is NOT posted, ever.

            prepared_lines = prepared.get("lines") or []

            debit_ids = {

                str(line.get("account_id"))

                for line in prepared_lines

                if float(line.get("debit") or 0) > 0

            }

            expected = str(inventory_ledger.get("id")) if inventory_ledger else ""

            if not prepared_lines or expected not in debit_ids:

                # Cleanup ONLY where supported: a DRAFT entry may be deleted

                # (the DB guard protects POSTED/reversed entries only).  A

                # cleanup failure is reported honestly — never swallowed.

                cleanup = "not attempted"

                try:

                    from app.database import delete_one as _delete_one



                    await _delete_one(

                        "journal_entries",

                        row_id=uuid.UUID(str(entry["id"])),

                        organization_id=organization_id,

                    )

                    cleanup = "draft deleted"

                except Exception as cleanup_exc:  # noqa: BLE001

                    cleanup = f"draft DELETE FAILED: {str(cleanup_exc)[:160]}"

                    log.warning(

                        "tools.create_purchase_bill.invariant_draft_cleanup_failed",

                        entry_id=str(entry.get("id")),

                        error=str(cleanup_exc)[:200],

                    )

                log.warning(

                    "tools.create_purchase_bill.posting_invariant_refused",

                    entry_id=str(entry.get("id")),

                    expected_inventory_account=expected,

                    prepared_debit_accounts=sorted(debit_ids),

                    cleanup=cleanup,

                )

                return ToolResult(

                    tool_name="create_purchase_bill",

                    success=False,

                    error=(

                        "POSTING INVARIANT REFUSED: the journal for this "

                        "INVENTORY purchase would debit "

                        f"{sorted(debit_ids) or 'no debit line'} instead of the "

                        f"Inventory valuation ledger {expected or '(unresolved)'}"

                        f". The entry was NOT posted ({cleanup}). The bill "

                        "record exists but is NOT journalised or verified — "

                        "do not treat this transaction as recorded; report it "

                        "for reconciliation."

                    ),

                )

        if entry.get("id"):

            try:

                entry_id = uuid.UUID(entry["id"])

                await accounting_service.validate_journal(entry_id=entry_id)

                await accounting_service.post_journal(entry_id=entry_id)

                data["journal_posted"] = True

            except Exception as exc:  # noqa: BLE001 — never fake success

                log.warning(

                    "tools.create_purchase_bill.post_journal_failed",

                    entry_id=str(entry.get("id")),

                    error=str(exc)[:300],

                )

                data["journal_posted"] = False

                data["journal_warning"] = (

                    f"Journal prepared but posting failed: {exc}"

                )



        if data.get("journal_posted"):

            # CASH settlement: the journal credited Bank/Cash directly —

            # mark the bill settled so a later supplier payment cannot

            # credit cash a second time (double-payment hazard).

            if journal_result.get("settlement") == "CASH":

                try:

                    await purchase_service.mark_bill_paid(

                        organization_id,

                        bill_id=uuid.UUID(str(data["id"])),

                        amount=amount,

                    )

                    data["bill_marked_paid"] = True

                except Exception as exc:  # noqa: BLE001 — surface, don't fail

                    log.warning(

                        "tools.create_purchase_bill.mark_paid_failed",

                        bill_id=str(data.get("id")),

                        error=str(exc)[:300],

                    )

                    data["journal_warning"] = (

                        "The cash journal posted but the bill could not be "

                        f"marked paid: {exc}. Record NO second payment for "

                        "this bill or cash will be credited twice."

                    )



            # PERPETUAL INVENTORY: record the RECEIPT movements with EXACTLY

            # the quantities/costs on the persisted bill lines.  Only after a

            # posted journal — an unposted journal never moved value into

            # Inventory, so the quantity ledger must not move either.

            if is_inventory:

                stock_warnings: list = []

                received: list = []

                lines = data.get("items") or kw.get("items") or []

                for line in lines:

                    pid = line.get("product_id")

                    if not pid:

                        stock_warnings.append(

                            f"Line '{line.get('description')}' has no linked "

                            "catalogue product — its quantity was NOT added "

                            "to the stock ledger."

                        )

                        continue

                    try:

                        qty = float(line.get("quantity") or 0)

                        gross = qty * float(line.get("unit_price") or 0)

                        discount = float(line.get("discount_amount") or 0)

                        unit_cost = (gross - discount) / qty if qty else 0.0

                        movement = await inventory_service.receive_stock(

                            organization_id,

                            product_id=uuid.UUID(str(pid)),

                            quantity=qty,

                            unit_cost=round(unit_cost, 4),

                            source_type="purchase_bill",

                            source_id=uuid.UUID(str(data["id"])),

                            movement_date=data.get("bill_date"),

                            description=line.get("description"),

                        )

                        received.append({

                            "product_id": str(pid),

                            "quantity": qty,

                            "unit_cost": round(unit_cost, 4),

                            "movement_id": str(movement.get("id")),

                        })

                    except Exception as exc:  # noqa: BLE001 — never fatal

                        stock_warnings.append(

                            f"Stock receipt failed for line "

                            f"'{line.get('description')}': {exc}"

                        )

                if received:

                    data["stock_received"] = received

                if stock_warnings:

                    data["stock_warning"] = " ".join(stock_warnings)

    return ToolResult(tool_name="create_purchase_bill", success=True, data=data)



async def _get_purchase_bill(organization_id: uuid.UUID, **kw) -> ToolResult:

    # REFERENCE-SHAPED ID (2026-10-19, same class as get_invoice): a

    # non-uuid bill_id ("PUR-000013") resolves READ-ONLY by number instead

    # of dying inside uuid coercion.

    bill_id = kw.get("bill_id")

    if bill_id:

        try:

            uuid.UUID(str(bill_id))

        except (ValueError, TypeError):

            from app.database import fetch_many as _fm



            rows = await _fm(

                "purchase_bills",

                filters={"organization_id": str(organization_id),

                         "bill_number": str(bill_id).strip()},

                limit=1,

            ) or []

            if not rows:

                return ToolResult(

                    tool_name="get_purchase_bill",

                    success=False,

                    error=(

                        f"No purchase bill numbered {str(bill_id)!r} exists "

                        "in your books."

                    ),

                )

            bill_id = str(rows[0]["id"])

    data = await purchase_service.get_purchase_bill(

        organization_id, bill_id=uuid.UUID(str(bill_id))

    )

    return ToolResult(tool_name="get_purchase_bill", success=True, data=data)



# ===================================================================

# EXPENSE TOOLS

# ===================================================================



async def _create_expense(organization_id: uuid.UUID, **kw) -> ToolResult:

    # account_id is a JOURNAL hint (validated by the accounting engine),

    # not an expense column — pop it before the service call.

    account_hint = _safe_account_hint(kw.pop("account_id", None))

    data = await expense_service.create_expense(organization_id=organization_id, **kw)

    # C3+C4: Atomic document + journal creation

    amount = float(data.get("total", 0) or data.get("subtotal", 0))

    if amount > 0:

        journal_result = await auto_journal(

            organization_id=organization_id,

            document_type="expense",

            document=data,

            amount=amount,

            transaction_date=data.get("expense_date", ""),

            description=data.get("description", f"Expense {data.get('id', '')}"),

            supplier_id=kw.get("supplier_id"),

            account_hint_id=account_hint,

            payment_method=kw.get("payment_method") or kw.get("payment_mode") or data.get("payment_mode") or data.get("payment_method"),

        )

        data.update(journal_result)

        # Auto-validate + auto-post the expense journal — the SAME

        # convention payment_service already implements for receipts and

        # payments: a confirmed expense is a final financial event, so

        # the ledger must reflect it immediately.  Without this the

        # journal stayed DRAFT while the session claimed VERIFIED.

        # Deterministic backend calls — never an LLM decision.

        # prepare_journal returns {"entry": <row>, "lines": [...]} —

        # the entry row is nested under "entry" (mirrors payment_service).

        prepared = journal_result.get("journal_entry") or {}

        entry = prepared.get("entry") or {}

        if entry.get("id"):

            try:

                entry_id = uuid.UUID(entry["id"])

                await accounting_service.validate_journal(entry_id=entry_id)

                await accounting_service.post_journal(entry_id=entry_id)

                data["journal_posted"] = True

                if data.get("id"):
                    try:
                        from app.repositories import expense_repository
                        await expense_repository.link_journal_to_expense(
                            expense_id=uuid.UUID(str(data["id"])),
                            journal_entry_id=entry_id,
                            status="PAID",
                        )
                        data["journal_entry_id"] = str(entry_id)
                        data["status"] = "PAID"
                    except Exception as link_exc:  # noqa: BLE001 — non-fatal if stubbed
                        log.warning("tools.create_expense.link_journal_failed", error=str(link_exc)[:200])

            except Exception as exc:  # noqa: BLE001 — posting failure must

                # not fake success: surface it as a warning; verification

                # will re-read the actual status from the database.

                log.warning(

                    "tools.create_expense.post_journal_failed",

                    entry_id=str(entry.get("id")),

                    error=str(exc)[:300],

                )

                data["journal_posted"] = False

                data["journal_warning"] = (

                    f"Journal prepared but posting failed: {exc}"

                )

        else:

            log.warning(

                "tools.create_expense.journal_entry_missing",

                keys=list(journal_result.keys()),

            )

    return ToolResult(tool_name="create_expense", success=True, data=data)



async def _classify_expense(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await expense_service.classify_expense(

        description=kw.get("description", ""),

        amount=kw.get("amount", 0),

        organization_id=organization_id,

    )

    return ToolResult(tool_name="classify_expense", success=True, data=data)



# ===================================================================

# PAYMENT TOOLS

# ===================================================================



async def _record_customer_receipt(organization_id: uuid.UUID, **kw) -> ToolResult:
    # Resolve invoice by invoice_id or invoice_number
    invoice_id = kw.pop("invoice_id", None)
    invoice_number = kw.pop("invoice_number", None)
    if not invoice_id and invoice_number:
        from app.database import fetch_many
        invoices = await fetch_many("invoices", filters={"organization_id": str(organization_id)}, limit=50)
        inv_str = str(invoice_number).strip().lstrip("0")
        for inv in (invoices or []):
            num = str(inv.get("invoice_number") or "")
            if invoice_number in num or (inv_str and inv_str in num.lstrip("0")):
                invoice_id = inv["id"]
                if "customer_id" not in kw and inv.get("customer_id"):
                    kw["customer_id"] = uuid.UUID(str(inv["customer_id"]))
                if float(kw.get("amount") or 0.0) <= 0:
                    kw["amount"] = max(0.0, float(inv.get("total") or 0.0) - float(inv.get("amount_paid") or 0.0))
                break

    if invoice_id:
        kw["invoice_id"] = uuid.UUID(str(invoice_id))

    if "customer_id" in kw and isinstance(kw["customer_id"], str):
        kw["customer_id"] = uuid.UUID(kw["customer_id"])
    elif "customer_id" not in kw and kw.get("customer_name"):
        cname = str(kw.pop("customer_name")).strip()
        found = await customer_service.search(organization_id, query=cname, limit=1)
        if found:
            kw["customer_id"] = uuid.UUID(str(found[0]["id"]))
        else:
            created = await customer_service.create(organization_id, name=cname)
            kw["customer_id"] = uuid.UUID(str(created["id"]))

    if not invoice_id and kw.get("customer_id"):
        from app.database import fetch_many
        customer_invs = await fetch_many(
            "invoices",
            filters={"organization_id": str(organization_id), "customer_id": str(kw["customer_id"])},
            limit=50,
        )
        valid_invs = [inv for inv in (customer_invs or []) if str(inv.get("status") or "").upper() not in ("VOID", "CANCELLED")]
        open_invs = [
            inv for inv in valid_invs
            if (float(inv.get("total") or 0.0) - float(inv.get("amount_paid") or 0.0)) > 0.01
            and str(inv.get("status") or "").upper() not in ("PAID", "SETTLED")
        ]
        amt = float(kw.get("amount") or 0.0)
        exact_matches = [inv for inv in open_invs if abs((float(inv.get("total") or 0.0) - float(inv.get("amount_paid") or 0.0)) - amt) < 0.01]
        if len(exact_matches) == 1:
            invoice_id = exact_matches[0]["id"]
            kw["invoice_id"] = uuid.UUID(str(invoice_id))
        elif len(open_invs) == 1 and (amt <= 0 or abs((float(open_invs[0].get("total") or 0.0) - float(open_invs[0].get("amount_paid") or 0.0)) - amt) < 0.01 or amt <= float(open_invs[0].get("total") or 0.0)):
            invoice_id = open_invs[0]["id"]
            kw["invoice_id"] = uuid.UUID(str(invoice_id))
            if amt <= 0:
                kw["amount"] = max(0.0, float(open_invs[0].get("total") or 0.0) - float(open_invs[0].get("amount_paid") or 0.0))
        elif not open_invs and valid_invs:
            paid_invs = [inv for inv in valid_invs if str(inv.get("status") or "").upper() in ("PAID", "SETTLED") or (float(inv.get("total") or 0.0) - float(inv.get("amount_paid") or 0.0)) <= 0.01]
            if paid_invs and str(kw.get("transaction_nature") or "").upper() not in ("ADVANCE", "DEPOSIT"):
                pi = paid_invs[0]
                return ToolResult(
                    tool_name="record_customer_receipt",
                    success=False,
                    error=(
                        f"Customer has no outstanding open invoices. Previous invoice {pi.get('invoice_number')} "
                        f"(Rs. {float(pi.get('total') or 0.0):,.2f}) is already fully collected (Status: PAID). "
                        f"Recording another collection without an open invoice would distort accounts receivable. "
                        f"If this is an advance customer deposit, please specify 'advance deposit' in your instruction."
                    ),
                )
    if "wht_rate" in kw and "wht_rate_percent" not in kw:
        kw["wht_rate_percent"] = kw.pop("wht_rate")
    if "withholding_tax_rate" in kw and "wht_rate_percent" not in kw:
        kw["wht_rate_percent"] = kw.pop("withholding_tax_rate")
    if "payment_mode" in kw and "payment_method" not in kw:
        kw["payment_method"] = kw.pop("payment_mode")
    if kw.get("payment_method"):
        _pm = str(kw["payment_method"]).strip().upper()
        if _pm in ("BANK", "BANK_TRANSFER", "TRANSFER", "BANK TRANSFER", "WIRE"):
            kw["payment_method"] = "BANK_TRANSFER"
        elif _pm in ("CASH",):
            kw["payment_method"] = "CASH"

    try:
        data = await payment_service.record_customer_receipt(organization_id=organization_id, **kw)
        return ToolResult(tool_name="record_customer_receipt", success=True, data=data)
    except ValueError as exc:
        return ToolResult(tool_name="record_customer_receipt", success=False, error=str(exc))


async def _record_supplier_payment(organization_id: uuid.UUID, **kw) -> ToolResult:
    # Resolve bill by bill_id or bill_number
    bill_id = kw.pop("bill_id", None)
    bill_number = kw.pop("bill_number", None)
    if not bill_id and bill_number:
        from app.database import fetch_many
        bills = await fetch_many("purchase_bills", filters={"organization_id": str(organization_id)}, limit=50)
        bill_str = str(bill_number).strip().lstrip("0")
        for b in (bills or []):
            num = str(b.get("bill_number") or "")
            ref = str(b.get("supplier_invoice_ref") or "")
            if (
                bill_number.lower() in num.lower()
                or (bill_str and bill_str in num.lstrip("0"))
                or (ref and bill_number.lower() in ref.lower())
                or (bill_str and bill_str in ref.lstrip("0"))
            ):
                bill_id = b["id"]
                if "supplier_id" not in kw and b.get("supplier_id"):
                    kw["supplier_id"] = uuid.UUID(str(b["supplier_id"]))
                if float(kw.get("amount") or 0.0) <= 0:
                    kw["amount"] = max(0.0, float(b.get("total") or 0.0) - float(b.get("amount_paid") or 0.0))
                break

    if bill_id:
        kw["bill_id"] = uuid.UUID(str(bill_id))

    if "supplier_id" in kw and isinstance(kw["supplier_id"], str):
        kw["supplier_id"] = uuid.UUID(kw["supplier_id"])
    elif "supplier_id" not in kw and kw.get("supplier_name"):
        sname = str(kw.pop("supplier_name")).strip()
        found = await supplier_service.search(organization_id, query=sname, limit=1)
        if found:
            kw["supplier_id"] = uuid.UUID(str(found[0]["id"]))
        else:
            created = await supplier_service.create(organization_id, name=sname)
            kw["supplier_id"] = uuid.UUID(str(created["id"]))

    if not bill_id and kw.get("supplier_id"):
        from app.database import fetch_many
        supplier_bills = await fetch_many(
            "purchase_bills",
            filters={"organization_id": str(organization_id), "supplier_id": str(kw["supplier_id"])},
            limit=50,
        )
        valid_bills = [b for b in (supplier_bills or []) if str(b.get("status") or "").upper() not in ("VOID", "CANCELLED")]
        open_bills = [
            b for b in valid_bills
            if (float(b.get("total") or 0.0) - float(b.get("amount_paid") or 0.0)) > 0.01
            and str(b.get("status") or "").upper() not in ("PAID", "SETTLED")
        ]
        amt = float(kw.get("amount") or 0.0)
        exact_matches = [b for b in open_bills if abs((float(b.get("total") or 0.0) - float(b.get("amount_paid") or 0.0)) - amt) < 0.01]
        if len(exact_matches) == 1:
            bill_id = exact_matches[0]["id"]
            kw["bill_id"] = uuid.UUID(str(bill_id))
        elif len(open_bills) == 1 and (amt <= 0 or abs((float(open_bills[0].get("total") or 0.0) - float(open_bills[0].get("amount_paid") or 0.0)) - amt) < 0.01 or amt <= float(open_bills[0].get("total") or 0.0)):
            bill_id = open_bills[0]["id"]
            kw["bill_id"] = uuid.UUID(str(bill_id))
            if amt <= 0:
                kw["amount"] = max(0.0, float(open_bills[0].get("total") or 0.0) - float(open_bills[0].get("amount_paid") or 0.0))
        elif not open_bills and valid_bills:
            paid_bills = [b for b in valid_bills if str(b.get("status") or "").upper() in ("PAID", "SETTLED") or (float(b.get("total") or 0.0) - float(b.get("amount_paid") or 0.0)) <= 0.01]
            if paid_bills and str(kw.get("transaction_nature") or "").upper() not in ("ADVANCE", "DEPOSIT"):
                pb = paid_bills[0]
                return ToolResult(
                    tool_name="record_supplier_payment",
                    success=False,
                    error=(
                        f"Supplier has no outstanding open bills. Previous bill {pb.get('bill_number')} "
                        f"(Rs. {float(pb.get('total') or 0.0):,.2f}) is already fully settled in your books (Status: PAID). "
                        f"Recording another payment will create an incorrect debit balance in Accounts Payable. "
                        f"If this is an advance payment, please specify 'advance' in your instruction."
                    ),
                )
    if "payment_mode" in kw and "payment_method" not in kw:
        kw["payment_method"] = kw.pop("payment_mode")
    if kw.get("payment_method"):
        _pm = str(kw["payment_method"]).strip().upper()
        if _pm in ("BANK", "BANK_TRANSFER", "TRANSFER", "BANK TRANSFER", "WIRE"):
            kw["payment_method"] = "BANK_TRANSFER"
        elif _pm in ("CASH",):
            kw["payment_method"] = "CASH"

    try:
        data = await payment_service.record_supplier_payment(organization_id=organization_id, **kw)
        return ToolResult(tool_name="record_supplier_payment", success=True, data=data)
    except ValueError as exc:
        return ToolResult(tool_name="record_supplier_payment", success=False, error=str(exc))



# ===================================================================

# BANK TOOLS

# ===================================================================



async def _list_bank_accounts(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await bank_service.list_bank_accounts(organization_id, is_active=kw.get("is_active"))

    return ToolResult(tool_name="list_bank_accounts", success=True, data=data)



async def _create_bank_account(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await bank_service.create_bank_account(organization_id=organization_id, **kw)

    return ToolResult(tool_name="create_bank_account", success=True, data=data)



async def _record_bank_transfer(organization_id: uuid.UUID, **kw) -> ToolResult:

    # Resolve bank account UUIDs from names if needed

    src = kw.get("source_bank_account_id")

    dst = kw.get("destination_bank_account_id")

    if src and not _is_uuid(src):

        resolved = await bank_service.resolve_bank_account(organization_id, name=src)

        if not resolved:

            return ToolResult(tool_name="record_bank_transfer", success=False, error=f"Cannot resolve source bank account: {src}")

        kw["source_bank_account_id"] = resolved["id"]

    if dst and not _is_uuid(dst):

        resolved = await bank_service.resolve_bank_account(organization_id, name=dst)

        if not resolved:

            return ToolResult(tool_name="record_bank_transfer", success=False, error=f"Cannot resolve destination bank account: {dst}")

        kw["destination_bank_account_id"] = resolved["id"]

    data = await payment_service.record_bank_transfer(organization_id=organization_id, **kw)

    return ToolResult(tool_name="record_bank_transfer", success=True, data=data)





def _is_uuid(val) -> bool:

    """Check if a string is a valid UUID."""

    try:

        uuid.UUID(str(val))

        return True

    except (ValueError, AttributeError):

        return False



# ===================================================================

# JOURNAL TOOLS

# ===================================================================



async def _prepare_journal(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await accounting_service.prepare_journal(organization_id=organization_id, **kw)

    return ToolResult(tool_name="prepare_journal", success=True, data=data)



async def _validate_journal(organization_id: uuid.UUID, **kw) -> ToolResult:

    eid = uuid.UUID(kw["entry_id"])
    try:
        data = await accounting_service.validate_journal(entry_id=eid)
        return ToolResult(tool_name="validate_journal", success=True, data=data)
    except Exception as exc:
        err_low = str(exc).lower()
        if "entry is posted" in err_low or "entry is validated" in err_low:
            entry = None
            try:
                entry = await accounting_service.get_entry(organization_id, entry_id=eid)
            except Exception:  # noqa: BLE001
                entry = None
            status = (entry or {}).get("status") or ("POSTED" if "posted" in err_low else "VALIDATED")
            return ToolResult(
                tool_name="validate_journal",
                success=True,
                data={
                    "success": True,
                    "already_validated": True,
                    "already_posted": str(status).upper() == "POSTED",
                    "status": status,
                    "entry_id": str(eid),
                },
            )
        raise



async def _post_journal(organization_id: uuid.UUID, **kw) -> ToolResult:

    eid = uuid.UUID(kw["entry_id"])
    try:
        data = await accounting_service.post_journal(entry_id=eid)
        return ToolResult(tool_name="post_journal", success=True, data=data)
    except Exception as exc:
        err_low = str(exc).lower()
        if "cannot be posted from status posted" in err_low or "already posted" in err_low:
            entry = None
            try:
                entry = await accounting_service.get_entry(organization_id, entry_id=eid)
            except Exception:  # noqa: BLE001
                entry = None
            return ToolResult(
                tool_name="post_journal",
                success=True,
                data={
                    "success": True,
                    "already_posted": True,
                    "status": (entry or {}).get("status") or "POSTED",
                    "entry_id": str(eid),
                },
            )
        raise



async def _reverse_journal(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await accounting_service.reverse_journal(entry_id=uuid.UUID(kw["entry_id"]), reason=kw.get("reason"))

    return ToolResult(tool_name="reverse_journal", success=True, data=data)


async def _create_compound_journal(organization_id: uuid.UUID, **kw) -> ToolResult:
    try:
        data = await record_compound_journal(
            organization_id=organization_id,
            transaction_date=kw.get("transaction_date"),
            description=kw.get("description", "Compound journal entry"),
            lines=kw.get("lines", []),
            entry_type=kw.get("entry_type", "MANUAL"),
            currency_code=kw.get("currency_code", "PKR"),
            user_id=kw.get("user_id"),
        )
        return ToolResult(tool_name="create_compound_journal", success=True, data=data)
    except Exception as exc:
        return ToolResult(tool_name="create_compound_journal", success=False, error=str(exc))



# ===================================================================

# REPORTING TOOLS

# ===================================================================



async def _get_general_ledger(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await reporting_service.get_general_ledger(organization_id, **kw)

    return ToolResult(tool_name="get_general_ledger", success=True, data=data)



async def _get_trial_balance(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await reporting_service.get_trial_balance(organization_id)

    return ToolResult(tool_name="get_trial_balance", success=True, data=data)



async def _get_profit_loss(organization_id: uuid.UUID, **kw) -> ToolResult:

    # Multi-step statement from the accounting hierarchy: Operating Revenue →

    # Cost of Sales → Gross Profit → Operating Expenses (Administrative /

    # Selling & Marketing / Distribution / Other Operating) → Operating Profit

    # → Other Income → Finance Costs → Tax Expense → Net Profit.

    # ``rows`` remains the flat per-account list, so every existing consumer

    # keeps working unchanged.

    data = await reporting_service.get_profit_loss_statement(organization_id)

    return ToolResult(tool_name="get_profit_loss", success=True, data=data)



async def _get_balance_sheet(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await reporting_service.get_balance_sheet(organization_id)

    return ToolResult(tool_name="get_balance_sheet", success=True, data=data)



async def _get_cash_flow(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await reporting_service.get_cash_flow(organization_id)

    return ToolResult(tool_name="get_cash_flow", success=True, data=data)



async def _list_expenses(organization_id: uuid.UUID, **kw) -> ToolResult:

    """List recorded expenses (read-only).  Supports optional

    ``from_date``/``to_date`` (ISO) — used by the deterministic

    expense-details fast path ("details of this month's expenses")."""

    from app.repositories import expense_repository



    rows = await expense_repository.list_expenses(organization_id, limit=100)

    from_date = kw.get("from_date")

    to_date = kw.get("to_date")

    if from_date:

        rows = [r for r in rows if (r.get("expense_date") or "") >= str(from_date)]

    if to_date:

        rows = [r for r in rows if (r.get("expense_date") or "") <= str(to_date)]

    return ToolResult(tool_name="list_expenses", success=True, data=rows)



async def _generate_report(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await reporting_service.generate_report(organization_id, **kw)

    return ToolResult(tool_name="generate_report", success=True, data=data)



# ===================================================================

# PROJECT TOOLS

# ===================================================================



async def _create_project(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await project_service.create(organization_id, **kw)

    return ToolResult(tool_name="create_project", success=True, data=data)



async def _get_project(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await project_service.get(organization_id, project_id=uuid.UUID(kw["project_id"]))

    return ToolResult(tool_name="get_project", success=True, data=data)



async def _get_project_profitability(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await project_service.get_profitability(organization_id, project_id=uuid.UUID(kw["project_id"]))

    return ToolResult(tool_name="get_project_profitability", success=True, data=data)



# ===================================================================

# QUOTATION TOOLS

# ===================================================================



async def _create_purchase_order(organization_id: uuid.UUID, **kw) -> ToolResult:
    """Create a Purchase Order or Request for Quotation (RFQ) in the ERP."""
    from app.services import purchase_order_service, supplier_service, product_service

    supplier_id = kw.get("supplier_id")
    supplier_name = kw.get("supplier_name") or kw.get("party_name") or kw.get("counterparty")
    if not supplier_id and supplier_name:
        supp_str = str(supplier_name).strip()
        supp_matches = await supplier_service.search(organization_id, query=supp_str, limit=10) or []
        exact_supp = next(
            (s for s in supp_matches if (s.get("name") or "").strip().lower() == supp_str.lower()),
            None,
        )
        if exact_supp:
            supplier_id = exact_supp["id"]
        else:
            new_supp = await supplier_service.create(organization_id, name=supp_str)
            supplier_id = new_supp["id"]

    if supplier_id and not isinstance(supplier_id, uuid.UUID):
        supplier_id = uuid.UUID(str(supplier_id))

    raw_items = [dict(it) for it in (kw.get("items") or []) if isinstance(it, dict)]
    if not raw_items:
        p_name = kw.get("product_name") or kw.get("item_name") or kw.get("description") or "Item"
        qty = kw.get("quantity") or 1
        price = kw.get("unit_price") or kw.get("price") or kw.get("amount") or 0
        try:
            qty_num = float(qty) if qty is not None else 1.0
        except (TypeError, ValueError):
            qty_num = 1.0
        try:
            price_num = float(price) if price is not None else 0.0
        except (TypeError, ValueError):
            price_num = 0.0
        raw_items = [{
            "description": p_name,
            "quantity": qty_num if qty_num > 0 else 1.0,
            "unit_price": price_num if price_num >= 0 else 0.0,
        }]

    # Resolve explicit header/line sales tax cleanly when specified in PO/RFQ
    header_tax_rate = kw.get("tax_rate_percent") if kw.get("tax_rate_percent") is not None else kw.get("tax_rate")
    header_tax_amt = kw.get("tax_amount")
    if header_tax_amt is not None:
        try:
            remaining_tax = round(float(header_tax_amt), 2)
        except (TypeError, ValueError):
            remaining_tax = 0.0
        subtotals = [
            round(float(it.get("quantity") or 1.0) * float(it.get("unit_price") or 0.0), 2)
            for it in raw_items
        ]
        total_sub = sum(subtotals)
        if remaining_tax > 0 and not any(float(it.get("tax_amount") or 0.0) > 0 for it in raw_items):
            for idx, it in enumerate(raw_items):
                if idx == len(raw_items) - 1:
                    it["tax_amount"] = round(remaining_tax, 2)
                elif total_sub > 0:
                    share = round(float(header_tax_amt) * (subtotals[idx] / total_sub), 2)
                    it["tax_amount"] = share
                    remaining_tax = round(remaining_tax - share, 2)
                else:
                    it["tax_amount"] = 0.0
    elif header_tax_rate is not None:
        try:
            rate_val = float(header_tax_rate)
        except (TypeError, ValueError):
            rate_val = 0.0
        if rate_val > 0:
            for it in raw_items:
                if float(it.get("tax_amount") or 0.0) <= 0:
                    line_sub = float(it.get("quantity") or 1.0) * float(it.get("unit_price") or 0.0)
                    it["tax_amount"] = round(line_sub * (rate_val / 100.0), 2)

    is_inventory = kw.get("transaction_nature") == "INVENTORY" or any(item.get("is_inventory") for item in raw_items)
    org_products = await purchase_order_service._load_org_products_safe(organization_id)
    for item in raw_items:
        desc = str(item.get("description") or item.get("product_name") or "").strip()
        if desc and not item.get("description"):
            item["description"] = desc
        if desc and not item.get("product_id"):
            matched = purchase_order_service._match_catalogue_product_for_line(
                {"description": desc}, org_products
            )
            if not matched:
                # Fallback search in case _load_org_products_safe is mocked empty in unit tests
                try:
                    hits = await product_service.search(organization_id, query=desc, limit=10) or []
                    matched = purchase_order_service._match_catalogue_product_for_line(
                        {"description": desc}, hits
                    )
                except Exception:
                    matched = None
            if matched and matched.get("id"):
                item["product_id"] = matched["id"]
            elif is_inventory or not purchase_order_service._looks_like_service(desc):
                cost_p = float(item.get("unit_price") or item.get("cost_price") or 0.0)
                try:
                    new_prod = await product_service.create(
                        organization_id,
                        name=desc,
                        unit_price=0.0,
                        cost_price=cost_p,
                        is_stock_tracked=True,
                    )
                    if new_prod and new_prod.get("id"):
                        item["product_id"] = new_prod["id"]
                        org_products.append(new_prod)
                except Exception as exc:
                    log.warning("tools.create_purchase_order.product_create_failed", item=desc, error=str(exc)[:200])

    status = str(kw.get("status") or "RFQ").upper()
    order_date = kw.get("order_date") or kw.get("date")
    data = await purchase_order_service.create_order(
        organization_id=organization_id,
        supplier_id=supplier_id,
        items=raw_items,
        status=status,
        order_date=str(order_date) if order_date else None,
        expected_delivery_date=str(kw.get("expected_delivery_date") or "") or None,
        notes=kw.get("notes"),
        terms=kw.get("terms"),
    )
    po_num = data.get("po_number") or "PO"
    created_msg = (
        f"Purchase order {po_num} created with status {status}."
        if status == "ORDERED"
        else f"Vendor RFQ {po_num} created with status {status}."
    )
    return ToolResult(
        tool_name="create_purchase_order",
        success=True,
        data=data,
        message=created_msg,
    )


async def _get_purchase_order(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import purchase_order_service
    order_id = kw.get("order_id")
    if order_id:
        if not isinstance(order_id, uuid.UUID):
            order_id = uuid.UUID(str(order_id))
        data = await purchase_order_service.get_order_with_items(organization_id, order_id=order_id)
    else:
        po_num = kw.get("po_number") or kw.get("query")
        orders = await purchase_order_service.list_orders(organization_id, query=po_num)
        data = orders[0] if orders else None
    return ToolResult(
        tool_name="get_purchase_order",
        success=bool(data),
        data=data,
        message=f"Purchase order: {data.get('po_number') if data else 'Not found'}",
        error=None if data else "Purchase order not found.",
    )


async def _create_quotation(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await quotation_service.create_quotation(organization_id=organization_id, **kw)

    return ToolResult(tool_name="create_quotation", success=True, data=data)



async def _convert_quotation(organization_id: uuid.UUID, **kw) -> ToolResult:

    # Quotation → Invoice cross-module lifecycle: creates the invoice with

    # quotation source linkage, posts the receivable journal via the

    # deterministic accounting engine, then marks the quotation CONVERTED.

    if kw.get("quotation_id") and not isinstance(kw["quotation_id"], uuid.UUID):

        kw["quotation_id"] = uuid.UUID(str(kw["quotation_id"]))

    data = await quotation_service.convert_quotation(organization_id=organization_id, **kw)

    return ToolResult(tool_name="convert_quotation", success=True, data=data)



# ===================================================================

# CREDIT NOTE TOOLS

# ===================================================================



async def _normalize_return_args(

    organization_id: uuid.UUID, kw: Dict[str, Any], *, kind: str

) -> Dict[str, Any]:

    """FAITHFUL CARRY + SCHEMA GATE for the two return-document tools.



    (2026-10-19, stage-0 lanes: the executed credit note lost its

    ``invoice_id`` and line prices — total 0, no reversal journal; the

    debit note failed with an unresolvable supplier.)



    * ``invoice_number`` / ``bill_number`` are RESOLVED into the uuid the

      service requires (a reference the user typed must survive to the row);

    * missing line prices are DERIVED arithmetically from the stated total

      and quantity (the derivable-half doctrine — arithmetic, never a guess);

    * a document that would carry a ZERO total is REFUSED before any write,

      with the exact value the user must state — never a hollow document

      that claims success while reversing nothing.



    Consumed helper keys are stripped so they never reach the repository.

    """

    kw = dict(kw or {})



    def _uuid_ok(value: Any) -> bool:

        try:

            uuid.UUID(str(value))

            return True

        except (ValueError, TypeError):

            return False



    # REFERENCE-SHAPED ID FIX (live 2026-10-19): models sometimes write the

    # document NUMBER into the uuid field ("INV-000014" as invoice_id) —

    # the service's uuid coercion then died with "badly formed hexadecimal

    # UUID string" AFTER the validator already approved the call.  A

    # non-uuid value in *_id is resolved AS the number instead.

    # Cross-kind hygiene: the other document's reference never rides along.

    num = ""

    if kind == "credit_note":

        kw.pop("bill_id", None)

        kw.pop("bill_number", None)

        num = str(kw.pop("invoice_number", "") or "").strip()

        raw_inv = kw.pop("invoice_id", None)

        if raw_inv and not _uuid_ok(raw_inv):

            num = num or str(raw_inv).strip()

            raw_inv = None

        if raw_inv:

            kw["invoice_id"] = str(raw_inv)

        if not kw.get("invoice_id") and num:

            from app.database import fetch_many as _fm



            rows = await _fm(

                "invoices",

                filters={"organization_id": str(organization_id),

                         "invoice_number": num},

                limit=1,

            ) or []

            if rows:

                kw["invoice_id"] = str(rows[0]["id"])

    else:

        kw.pop("invoice_id", None)

        kw.pop("invoice_number", None)

        bill_no = str(kw.pop("bill_number", "") or "").strip()

        raw_bill = kw.pop("bill_id", None)

        if raw_bill and not _uuid_ok(raw_bill):

            bill_no = bill_no or str(raw_bill).strip()

            raw_bill = None

        if raw_bill:

            kw["bill_id"] = str(raw_bill)

        if not kw.get("bill_id") and bill_no:

            from app.database import fetch_many as _fm



            rows = await _fm(

                "purchase_bills",

                filters={"organization_id": str(organization_id),

                         "bill_number": bill_no},

                limit=1,

            ) or []

            if rows:

                kw["bill_id"] = str(rows[0]["id"])



    amount = kw.pop("amount", None)

    try:

        amount = float(amount) if amount is not None else None

    except (TypeError, ValueError):

        amount = None

    qty_raw = kw.pop("quantity", None)

    description = (

        kw.pop("item_description", None) or kw.pop("description", None)

    )

    items = kw.get("items") or []

    if not items and description:

        qty = float(qty_raw) if qty_raw not in (None, "", 0) else 1.0

        unit_price = (

            round(amount / qty, 2)

            if amount and qty and amount > 0

            else None

        )

        items = [{"description": str(description).strip(),

                  "quantity": qty, "unit_price": unit_price}]

    priced = []

    for raw_line in items or ():

        line = dict(raw_line)

        if (line.get("unit_price") in (None, "", 0)

                and amount and amount > 0):

            line_qty = float(line.get("quantity") or 1) or 1.0

            line["unit_price"] = round(amount / line_qty, 2)

        # LINE PARITY (live 2026-10-19, CRN-000003): the credit-note /

        # purchase-return repositories compute the document total from

        # ``line_total`` — a line carrying only quantity × unit_price

        # stored a ZERO-total document while the validator approved the

        # call.  The invoice service has this parity law; the return lanes

        # never did.  Compute it here so BOTH tools inherit it.

        if line.get("line_total") in (None, ""):

            try:

                line_qty = float(line.get("quantity") or 0)

                line_unit = float(line.get("unit_price") or 0)

            except (TypeError, ValueError):

                line_qty, line_unit = 0.0, 0.0

            if line_qty > 0 and line_unit > 0:

                line["line_total"] = round(line_qty * line_unit, 2)

        priced.append(line)

    if priced:

        kw["items"] = priced



    total = 0.0

    for line in kw.get("items") or ():

        try:

            total += float(line.get("quantity") or 0) * float(

                line.get("unit_price") or 0)

        except (TypeError, ValueError):

            continue

    if total <= 0:

        raise ValueError(

            f"This {kind.replace('_', ' ')} would record a ZERO amount — "

            "no document was created. State the amount (and quantity if "

            "more than one unit) and I will record it properly."

        )

    return kw





async def _create_credit_note(organization_id: uuid.UUID, **kw) -> ToolResult:

    kw = await _normalize_return_args(organization_id, kw, kind="credit_note")

    data = await credit_note_service.create_credit_note(organization_id=organization_id, **kw)

    # C3+C4 (mirrors create_invoice): a customer return is a real

    # receivable event — the REVERSAL journal (Dr revenue / Cr receivable)

    # is built deterministically from the document, auto-validated,

    # auto-posted, source-tied back to the note, and the note leaves DRAFT

    # so receivables/aging views reflect the credit.  Never an LLM choice.

    amount = float(data.get("total", 0))

    if amount > 0:

        journal_result = await auto_journal(

            organization_id=organization_id,

            document_type="credit_note",

            document=data,

            amount=amount,

            transaction_date=data.get("credit_note_date", ""),

            description=(

                f"Credit note {data.get('credit_note_number', data.get('id', ''))}"

            ),

            customer_id=(

                uuid.UUID(str(data["customer_id"]))

                if data.get("customer_id") else None

            ),

        )

        data.update(journal_result)

        prepared = journal_result.get("journal_entry") or {}

        entry = prepared.get("entry") or {}

        if entry.get("id"):

            try:

                entry_id = uuid.UUID(entry["id"])

                await accounting_service.validate_journal(entry_id=entry_id)

                await accounting_service.post_journal(entry_id=entry_id)

                from app.repositories import credit_note_repository as cn_repo



                await cn_repo.link_journal_to_credit_note(

                    credit_note_id=uuid.UUID(str(data["id"])),

                    journal_entry_id=entry_id,

                )

                await cn_repo.mark_issued(

                    credit_note_id=uuid.UUID(str(data["id"]))

                )

                data["journal_entry_id"] = str(entry_id)

                data["status"] = "ISSUED"

                data["journal_posted"] = True

            except Exception as exc:  # noqa: BLE001 — never fake success

                log.warning(

                    "tools.create_credit_note.post_journal_failed",

                    entry_id=str(entry.get("id")),

                    error=str(exc)[:300],

                )

                data["journal_posted"] = False

                data["journal_warning"] = (

                    f"Journal prepared but posting failed: {exc}"

                )

    return ToolResult(tool_name="create_credit_note", success=True, data=data)



# ===================================================================

# PURCHASE RETURN TOOLS

# ===================================================================



async def _create_purchase_return(organization_id: uuid.UUID, **kw) -> ToolResult:

    kw = await _normalize_return_args(

        organization_id, kw, kind="purchase_return"

    )

    data = await purchase_return_service.create_purchase_return(organization_id=organization_id, **kw)

    # C3+C4 (mirrors create_invoice / create_purchase_bill): a goods

    # return to the supplier is a real payable event — the REVERSAL journal

    # (Dr payable / Cr expense-asset) is built deterministically from the

    # document, auto-validated, auto-posted, source-tied back to the row,

    # and the return leaves DRAFT (OPEN) so payables/aging views reflect

    # it.  Never an LLM choice.

    amount = float(data.get("total", 0))

    if amount > 0:

        journal_result = await auto_journal(

            organization_id=organization_id,

            document_type="purchase_return",

            document=data,

            amount=amount,

            transaction_date=data.get("return_date", ""),

            description=(

                f"Purchase return {data.get('return_number', data.get('id', ''))}"

            ),

            supplier_id=(

                uuid.UUID(str(data["supplier_id"]))

                if data.get("supplier_id") else None

            ),

        )

        data.update(journal_result)

        prepared = journal_result.get("journal_entry") or {}

        entry = prepared.get("entry") or {}

        if entry.get("id"):

            try:

                entry_id = uuid.UUID(entry["id"])

                await accounting_service.validate_journal(entry_id=entry_id)

                await accounting_service.post_journal(entry_id=entry_id)

                from app.repositories import purchase_return_repository as pr_repo



                await pr_repo.link_journal_to_purchase_return(

                    return_id=uuid.UUID(str(data["id"])),

                    journal_entry_id=entry_id,

                )

                await pr_repo.mark_open(

                    return_id=uuid.UUID(str(data["id"]))

                )

                data["journal_entry_id"] = str(entry_id)

                data["status"] = "OPEN"

                data["journal_posted"] = True

            except Exception as exc:  # noqa: BLE001 — never fake success

                log.warning(

                    "tools.create_purchase_return.post_journal_failed",

                    entry_id=str(entry.get("id")),

                    error=str(exc)[:300],

                )

                data["journal_posted"] = False

                data["journal_warning"] = (

                    f"Journal prepared but posting failed: {exc}"

                )

    return ToolResult(tool_name="create_purchase_return", success=True, data=data)



# ===================================================================

# EXPENSE PAYMENT TOOL

# ===================================================================



async def _record_expense_payment(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await payment_service.record_supplier_payment(organization_id=organization_id, **kw)

    return ToolResult(tool_name="record_expense_payment", success=True, data=data)



# ===================================================================

# EMPLOYEE TOOLS

# ===================================================================

# Quick-entry module: ONLY full_name + date_of_joining + basic_salary are

# mandatory.  Allowances are NEVER parsed in Python — the model structures

# the user's natural-language sentence into allowances=[{description,

# amount, frequency, allowance_type, effective_from}] and the service

# validates each entry and writes the rows.  Validation failures come back

# as success=False with a message written FOR THE MODEL to act on (it names

# what to ask the user).



async def _search_employee(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await employee_service.search(

        organization_id, query=kw.get("query", ""), limit=kw.get("limit", 25)

    )

    return ToolResult(tool_name="search_employee", success=True, data=data)





async def _get_employee(organization_id: uuid.UUID, **kw) -> ToolResult:

    try:

        data = await employee_service.get(

            organization_id,

            employee=kw.get("employee"),

            employee_id=kw.get("employee_id"),

        )

    except employee_service.EmployeeInputError as exc:

        return ToolResult(tool_name="get_employee", success=False, error=str(exc))

    return ToolResult(tool_name="get_employee", success=True, data=data)





async def _create_employee(organization_id: uuid.UUID, **kw) -> ToolResult:

    try:
        if "name" in kw and "full_name" not in kw:
            kw["full_name"] = kw.pop("name")
        if "employee_name" in kw and "full_name" not in kw:
            kw["full_name"] = kw.pop("employee_name")
        if "salary" in kw and "basic_salary" not in kw:
            kw["basic_salary"] = kw.pop("salary")
        if "joining_date" in kw and "date_of_joining" not in kw:
            kw["date_of_joining"] = kw.pop("joining_date")
        if "transaction_date" in kw and "date_of_joining" not in kw:
            kw["date_of_joining"] = kw.pop("transaction_date")
        if "date" in kw and "date_of_joining" not in kw:
            kw["date_of_joining"] = kw.pop("date")
        if "date_of_joining" in kw and str(kw["date_of_joining"]).strip().upper() == "TODAY":
            from datetime import date
            kw["date_of_joining"] = date.today().isoformat()

        if not kw.get("full_name"):
            return ToolResult(tool_name="create_employee", success=False, error="Employee full name is required.")
        if not kw.get("date_of_joining"):
            return ToolResult(tool_name="create_employee", success=False, error="Date of joining is required (e.g. YYYY-MM-DD, DD/MM/YYYY, or TODAY).")
        if kw.get("basic_salary") is None:
            return ToolResult(tool_name="create_employee", success=False, error="Basic salary amount is required.")

        data = await employee_service.create(organization_id, **kw)

    except employee_service.EmployeeInputError as exc:

        return ToolResult(tool_name="create_employee", success=False, error=str(exc))

    return ToolResult(tool_name="create_employee", success=True, data=data)





async def _set_employee_allowances(organization_id: uuid.UUID, **kw) -> ToolResult:

    try:

        data = await employee_service.set_allowances(organization_id, **kw)

    except employee_service.EmployeeInputError as exc:

        return ToolResult(

            tool_name="set_employee_allowances", success=False, error=str(exc)

        )

    return ToolResult(tool_name="set_employee_allowances", success=True, data=data)





# Payroll — Phase 2 of the Employees module.  The service COMPUTES each salary

# from the records (basic + active monthly allowances − deductions) and posts

# the journal; the model only supplies what it read from the user.  A run whose

# journal failed is reported as a FAILED call (never a silent success), and the

# computation is always returned so the agent can explain the real state.

async def _run_payroll(organization_id: uuid.UUID, **kw) -> ToolResult:

    if "withholding_tax" in kw and "apply_income_tax" not in kw:
        kw["apply_income_tax"] = bool(kw.pop("withholding_tax"))
    if "deduct_tax" in kw and "apply_income_tax" not in kw:
        kw["apply_income_tax"] = bool(kw.pop("deduct_tax"))

    try:

        data = await payroll_service.run_payroll(organization_id, **kw)

    except payroll_service.PayrollInputError as exc:

        return ToolResult(tool_name="run_payroll", success=False, error=str(exc))

    if not data.get("journal_posted"):

        return ToolResult(

            tool_name="run_payroll",

            success=False,

            error=(

                "The payroll journal could not be posted: "

                f"{data.get('journal_error')} — report this to the user; the "

                "run is NOT recorded."

            ),

            data=data,

        )

    return ToolResult(tool_name="run_payroll", success=True, data=data)





async def _pay_employee_salary(organization_id: uuid.UUID, **kw) -> ToolResult:

    if "withholding_tax" in kw and "apply_income_tax" not in kw:
        kw["apply_income_tax"] = bool(kw.pop("withholding_tax"))
    if "deduct_tax" in kw and "apply_income_tax" not in kw:
        kw["apply_income_tax"] = bool(kw.pop("deduct_tax"))

    try:

        data = await payroll_service.pay_employee_salary(organization_id, **kw)

    except payroll_service.PayrollInputError as exc:

        return ToolResult(

            tool_name="pay_employee_salary", success=False, error=str(exc)

        )

    if not data.get("journal_posted"):

        return ToolResult(

            tool_name="pay_employee_salary",

            success=False,

            error=(

                "The salary-payment journal could not be posted: "

                f"{data.get('journal_error')} — report this to the user; the "

                "payment is NOT recorded."

            ),

            data=data,

        )

    return ToolResult(tool_name="pay_employee_salary", success=True, data=data)



# ===================================================================

# REGISTER ALL TOOLS

# ===================================================================



# Customer

register("search_customer", handler=_search_customer, read_only=True, args_model=SearchCustomerArgs, description="Search customers by name or code")

register("get_customer", handler=_get_customer, read_only=True, args_model=GetCustomerArgs, description="Get customer details")

register("create_customer", handler=_create_customer, read_only=False, contract=contract_from_callable(customer_service.create), args_model=CreateCustomerArgs, description="Create a new customer")

register("get_customer_ledger", handler=_get_customer_ledger, read_only=True, args_model=GetCustomerLedgerArgs, description="Get customer ledger")



# Employee — quick-entry master data (mandatory: full_name, date_of_joining,

# basic_salary).  Allowances arrive already STRUCTURED by the model; the

# service validates each component and writes one row per part.

register("search_employee", handler=_search_employee, read_only=True, args_model=SearchEmployeeArgs, description="Search employees by name, code, department or designation")

register("get_employee", handler=_get_employee, read_only=True, args_model=GetEmployeeArgs, description="Get one employee's full details plus allowance records")

register("create_employee", handler=_create_employee, read_only=False, contract=contract_from_callable(employee_service.create), args_model=CreateEmployeeArgs, description="Create an employee: mandatory full_name, date_of_joining, basic_salary; every other detail is optional")

register("set_employee_allowances", handler=_set_employee_allowances, read_only=False, contract=contract_from_callable(employee_service.set_allowances), args_model=SetEmployeeAllowancesArgs, description="Record an employee's allowances: structure the user's natural-language sentence into allowances=[{description, amount, frequency(monthly|one-time|annual), allowance_type, effective_from}] and pass raw_text; Python validates each entry and writes the rows (rejections name what to ask the user)")



# Payroll — the model decides WHICH tool and the settlement treatment; the

# service computes every amount from the employee records and posts the journal.

register("run_payroll", handler=_run_payroll, read_only=False, contract=contract_from_callable(payroll_service.run_payroll, extra_arguments=("withholding_tax", "deduct_tax", "days_absent", "employee_absences", "absences")), args_model=RunPayrollArgs, description="Run payroll for every active employee: computes gross salary, actual days worked based on organization leave policy (absences <= allowed leaves receive full salary; excess days deducted at 1/30th), Section 149 salary tax deductions (auto-applied), and posts ONE journal — Dr Gross Salaries / Cr WHT Payable u/s 149 / Cr Accrued Salaries (or Cr Bank when payment_method=PAID). Pass payment_method=PAID when paid immediately, ACCRUED when owed (default)")

register("pay_employee_salary", handler=_pay_employee_salary, read_only=False, contract=contract_from_callable(payroll_service.pay_employee_salary, extra_arguments=("withholding_tax", "deduct_tax", "days_absent", "absences")), args_model=PayEmployeeSalaryArgs, description="Pay ONE employee's salary (settles the accrual): resolves employee by code/name, calculates salary based on organization leave policy and days_absent, debits Accrued Salaries (or Salaries expense) and credits bank/cash. Automatically applies Section 149 salary income tax into WHT Payable u/s 149")



# Supplier

register("search_supplier", handler=_search_supplier, read_only=True, args_model=SearchSupplierArgs, description="Search suppliers by name or code")

register("get_supplier", handler=_get_supplier, read_only=True, args_model=GetSupplierArgs, description="Get supplier details")

register("create_supplier", handler=_create_supplier, read_only=False, contract=contract_from_callable(supplier_service.create), args_model=CreateSupplierArgs, description="Create a new supplier")

register("get_supplier_ledger", handler=_get_supplier_ledger, read_only=True, args_model=GetSupplierLedgerArgs, description="Get supplier ledger")
register("get_open_payables", handler=_get_open_payables, read_only=True, args_model=GetOpenPayablesArgs, description="Fetch open and unpaid purchase bills with outstanding balances and upcoming due dates across all suppliers (or for one supplier)")
register("get_open_receivables", handler=_get_open_receivables, read_only=True, args_model=GetOpenReceivablesArgs, description="Fetch open and unpaid sales invoices with outstanding balances and upcoming due dates across all customers (or for one customer)")



# Account

register("search_account", handler=_search_account, read_only=True, args_model=SearchAccountArgs, description="Search chart of accounts")

register("get_chart_of_accounts", handler=_get_chart_of_accounts, read_only=True, args_model=GetChartOfAccountsArgs, description="Get full chart of accounts")

register("create_account", handler=_create_account, read_only=False, args_model=CreateAccountArgs, description="Create a new account. Optionally pass parent_account_name to file it under a section heading (e.g. 'Operating Expenses', 'Current Assets'); an existing heading of the same account type is reused, and a missing one is created automatically as a grouping account — the account never fails on a sparse chart")



# Invoice

register("create_invoice", handler=_create_invoice, read_only=False, contract=contract_from_callable(invoice_service.create_invoice, extra_arguments=("tax_pricing_mode", "tax_rate_percent", "tax_amount", "customer_name", "amount", "description")), args_model=CreateInvoiceArgs, description="Create a sales invoice with line items: pass items=[{description, quantity, unit_price, ...}] or total/amount. Supports tax_pricing_mode ('exclusive', 'inclusive', 'exempt'), tax_rate_percent (e.g. 18.0 for FBR, 16.0 for PRA, 15.0 for SRB/KPRA), and tax_amount")

register("get_invoice", handler=_get_invoice, read_only=True, args_model=GetInvoiceArgs, description="Get invoice details — pass invoice_id (uuid) OR invoice_number (the human number, e.g. INV-000011; exact match against this organization's books)")



# Purchase

register("create_purchase_bill", handler=_create_purchase_bill, read_only=False,

         contract=contract_from_callable(purchase_service.create_purchase_bill,

                                         extra_arguments=("account_id", "transaction_nature", "payment_method")),

         args_model=CreatePurchaseBillArgs,

         description="Create a purchase bill (supplier invoice). For INVENTORY purchases (resale stock) pass transaction_nature='INVENTORY' so the debit lands on the Inventory asset account, the product is created/linked in the catalogue, and the stock ledger records the receipt; pass payment_method='CASH' when the goods were paid for immediately (Cash/Bank is credited and the bill is marked paid)")

register("get_purchase_bill", handler=_get_purchase_bill, read_only=True, args_model=GetPurchaseBillArgs, description="Get purchase bill details")



# Expense

register("create_expense", handler=_create_expense, read_only=False, contract=contract_from_callable(expense_service.create_expense, extra_arguments=("account_id",)), args_model=CreateExpenseArgs, description="Record an expense")

register("classify_expense", handler=_classify_expense, read_only=True, args_model=ClassifyExpenseArgs, description="Classify expense category")



# Payment

register("record_customer_receipt", handler=_record_customer_receipt, read_only=False, contract=contract_from_callable(payment_service.record_customer_receipt, extra_arguments=("customer_name", "payment_mode", "wht_rate", "withholding_tax_rate")), args_model=RecordCustomerReceiptArgs, description="Record customer receipt with journal and allocation")

register("record_supplier_payment", handler=_record_supplier_payment, read_only=False, contract=contract_from_callable(payment_service.record_supplier_payment, extra_arguments=("supplier_name", "payment_mode", "wht_rate", "withholding_tax_rate")), args_model=RecordSupplierPaymentArgs, description="Record supplier payment with journal and allocation. Supports Section 153 Withholding Tax (WHT) deduction: pass wht_rate_percent (or wht_rate/withholding_tax_rate) and optionally wht_amount. Debits AP, credits Bank net, and credits WHT Payable u/s 153")



# Bank

register("list_bank_accounts", handler=_list_bank_accounts, read_only=True, args_model=ListBankAccountsArgs, description="List bank accounts")

register("create_bank_account", handler=_create_bank_account, read_only=False, args_model=CreateBankAccountArgs, description="Create a new bank account with linked GL account")

register("record_bank_transfer", handler=_record_bank_transfer, read_only=False, args_model=RecordBankTransferArgs, description="Record bank-to-bank transfer with journal")



# Journal

register("prepare_journal", handler=_prepare_journal, read_only=False, contract=contract_from_callable(accounting_service.prepare_journal), args_model=PrepareJournalArgs, description="Prepare a draft journal entry")

register("validate_journal", handler=_validate_journal, read_only=False, contract=contract_from_callable(accounting_service.validate_journal), args_model=ValidateJournalArgs, description="Validate a journal entry")

register("post_journal", handler=_post_journal, read_only=False, contract=contract_from_callable(accounting_service.post_journal), args_model=PostJournalArgs, description="Post a validated journal entry")

register("reverse_journal", handler=_reverse_journal, read_only=False, args_model=ReverseJournalArgs, description="Reverse a posted journal entry")
register(
    "create_compound_journal",
    handler=_create_compound_journal,
    read_only=False,
    contract=contract_from_callable(record_compound_journal),
    args_model=CreateCompoundJournalArgs,
    description="Create and post a compound multi-line journal entry directly. Lines must be balanced (total debits == total credits > 0). Each line must provide account_id, account_code, or account_name, and either debit or credit.",
)



# Sales — trusted cash-sale domain operation (deterministic journal)

# NOTE: record_cash_sale deliberately has NO argument contract.  It is a

# trusted domain operation whose signature (app/accounting_engine.record_cash_sale)

# carries BACKEND-RESOLVED parameters (cash_account_id, revenue_account_id,

# transaction_date, description) that the model must never supply.  Deriving a

# contract from that signature would (a) mark those resolved fields REQUIRED and

# reject the model's natural {"total": ...} call, and (b) add a contract line to

# the primed reasoning prompt, over its measured latency budget.  Validation is

# intentionally skipped ("cannot judge" -> never reject); the handler reads the

# optional items=[{product_id, quantity}] straight from **kw, and the perpetual

# inventory COGS trigger hangs off it (see _record_cash_sale).

register("record_cash_sale", handler=_record_cash_sale, read_only=False,
         args_model=RecordCashSaleArgs,
         description="Record an immediate cash sale: resolves Cash and Revenue accounts, prepares, validates and posts the journal via the accounting engine. Supports tax_pricing_mode ('exclusive', 'inclusive', 'exempt'), tax_rate_percent, and tax_amount to split gross vs net revenue and credit Sales Tax Output Payable (Account 2110). For sales of stock-tracked goods pass items=[{product_id, quantity}] to post Cost of Sales")



# CASH PURCHASE — a settled-acquisition journal, NEVER a bill/payable.  The

# handler resolves (or CREATES) the Cash/Bank ledger, debits Inventory/asset/

# expense, auto-validates + auto-posts, and for INVENTORY goods syncs the

# catalogue and receives stock units (cash purchases track units too).

register("record_cash_purchase", handler=_record_cash_purchase, read_only=False,
         args_model=RecordCashPurchaseArgs,
         description="Record an immediate CASH purchase (settled now — NOT a supplier bill, no payable is created): Dr Inventory (resale stock) / fixed-asset / expense and Cr Cash-or-Bank, resolving the debit and cash ledgers deterministically (creating a Cash account when the chart lacks one). For stock-resale goods pass transaction_nature='INVENTORY' and items=[{description, quantity, unit_price}] so the product is created/linked in the catalogue and the stock ledger receives the units")



# =====================================================================

# LOANS & FINANCING — controlled accounting objects (schedule = truth)

# =====================================================================



async def _record_loan(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Record a borrowing (direction=BORROWED) or lending (GIVEN).



    The service gathers terms, builds the amortization schedule, creates a

    DEDICATED ledger named with the unique narration, posts the initial

    journal (proceeds/advance) and auto-posts it — deterministic backend

    calls, never an LLM decision.

    """

    try:

        data = await loan_service.create_loan(

            organization_id,

            direction=kw.get("direction"),

            narration=kw.get("narration"),

            counterparty=kw.get("counterparty"),

            principal=kw.get("principal"),

            loan_date=kw.get("loan_date") or date.today().isoformat(),

            first_payment_date=kw.get("first_payment_date"),

            tenure_months=kw.get("tenure_months"),

            frequency=kw.get("frequency") or "MONTHLY",

            interest_rate=kw.get("interest_rate") or 0.0,

            interest_method=kw.get("interest_method") or "REDUCING",

            custom_interval_months=kw.get("custom_interval_months"),

            grace_months=kw.get("grace_months") or 0,

            balloon_amount=kw.get("balloon_amount") or 0.0,

            fees_charges=kw.get("fees_charges") or 0.0,

            purpose=kw.get("purpose"),

            currency_code=kw.get("currency_code") or "PKR",

            cash_account_id=_safe_account_hint(kw.pop("cash_account_id", None)),

            party_id=_safe_account_hint(kw.pop("party_id", None)),

        )

    except ValueError as exc:

        return ToolResult(tool_name="record_loan", success=False, error=str(exc))

    return ToolResult(tool_name="record_loan", success=True, data=data)





async def _record_loan_repayment(organization_id: uuid.UUID, **kw) -> ToolResult:

    try:

        data = await loan_service.record_installment_payment(

            organization_id,

            loan_id=uuid.UUID(str(kw["loan_id"])),

            installment_no=int(kw["installment_no"]),

            amount_paid=kw.get("amount_paid"),

            paid_date=kw.get("paid_date"),

        )

    except ValueError as exc:

        return ToolResult(tool_name="record_loan_repayment", success=False, error=str(exc))

    return ToolResult(tool_name="record_loan_repayment", success=True, data=data)





async def _list_loans(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await loan_service.list_loans(

        organization_id, direction=kw.get("direction"), status=kw.get("status")

    )

    return ToolResult(tool_name="list_loans", success=True, data={"loans": data})





async def _get_loan_schedule(organization_id: uuid.UUID, **kw) -> ToolResult:

    rows = await loan_service.get_schedule(

        organization_id, loan_id=uuid.UUID(str(kw["loan_id"]))

    )

    return ToolResult(tool_name="get_loan_schedule", success=True,

                      data={"schedule": rows})





async def _check_due_loan_installments(organization_id: uuid.UUID, **kw) -> ToolResult:

    """The scheduled-event sweep: installments due/overdue as of a date.

    The agent proposes the segregated journal (principal -> loan ledger,

    interest -> expense/income) for each — posting still obeys the

    confirmation gate (a due date does NOT mean cash was paid)."""

    rows = await loan_service.due_installments(

        organization_id, as_of=kw.get("as_of")

    )

    return ToolResult(tool_name="check_due_loan_installments", success=True,

                      data={"due_installments": rows})







# Loans — controlled accounting objects

register("record_loan", handler=_record_loan, read_only=False,

         contract=contract_from_callable(

             loan_service.create_loan,

             extra_arguments=("cash_account_id", "party_id")),

         args_model=RecordLoanArgs,

         description="Record a BORROWING (direction='BORROWED': Dr Bank / Cr Loan ledger) or a LENDING (direction='GIVEN': Dr Loan receivable / Cr Bank). Requires a UNIQUE descriptive narration (e.g. 'Loan - HBL - Vehicle Financing - 2026') that identifies the facility in every journal. Collect the terms up front: counterparty, purpose, principal, loan_date, first_payment_date, tenure_months, frequency (MONTHLY/QUARTERLY/SEMI_ANNUAL/ANNUALLY/CUSTOM), interest_rate (annual %), interest_method (REDUCING or FLAT), optional grace_months/balloon_amount/fees_charges. The service builds the full amortization schedule, creates a dedicated ledger under Long-Term Loans (or Loans Receivable) and posts the initial journal automatically")

register("record_loan_repayment", handler=_record_loan_repayment, read_only=False,

         contract=contract_from_callable(loan_service.record_installment_payment),

         args_model=RecordLoanRepaymentArgs,

         description="Settle one loan installment BY NUMBER. The principal/interest split comes from the schedule (never guessed): BORROWED posts Dr Loan ledger (principal) + Dr Interest Expense / Cr Bank; GIVEN posts Dr Bank / Cr Loan ledger (principal) + Cr Interest Income. Only interest reaches the P&L")

register("list_loans", handler=_list_loans, read_only=True,

         contract=contract_from_callable(loan_service.list_loans),

         args_model=ListLoansArgs,

         description="List loans with schedule-derived position: outstanding principal, current portion (principal due within 12 months), non-current portion, next due date, overdue count. direction='BORROWED' or 'GIVEN' filters")

register("get_loan_schedule", handler=_get_loan_schedule, read_only=True,

         contract=contract_from_callable(loan_service.get_schedule),

         args_model=GetLoanScheduleArgs,

         description="Full amortization schedule of one loan: installment no, due date, opening principal, principal, interest, total, closing principal, live status")

register("check_due_loan_installments", handler=_check_due_loan_installments, read_only=True,

         contract=contract_from_callable(loan_service.due_installments),

         args_model=CheckDueLoanInstallmentsArgs,

         description="Scheduled-event sweep: installments DUE or OVERDUE as of a date (default today), across all loans. Use it to propose the segregated installment journals (principal + interest) for confirmation — a due date alone never posts cash")







async def _record_loan_restructure(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Re-amortize the UNPAID future schedule under new terms.  Cash already

    moved (paid/partial installments) is never touched and no journal posts —

    a restructure changes future terms, not the ledger balance."""

    try:

        data = await loan_service.restructure_loan(

            organization_id,

            loan_id=uuid.UUID(str(kw["loan_id"])),

            first_payment_date=kw["first_payment_date"],

            tenure_months=int(kw["tenure_months"]),

            frequency=kw.get("frequency") or "MONTHLY",

            interest_rate=kw.get("interest_rate") or 0.0,

            interest_method=kw.get("interest_method") or "REDUCING",

            custom_interval_months=kw.get("custom_interval_months"),

            grace_months=kw.get("grace_months") or 0,

            balloon_amount=kw.get("balloon_amount") or 0.0,

            reason=kw.get("reason"),

        )

    except ValueError as exc:

        return ToolResult(tool_name="record_loan_restructure", success=False, error=str(exc))

    return ToolResult(tool_name="record_loan_restructure", success=True, data=data)





async def _write_off_loan(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Write off the real remaining principal with a segregated journal

    (forgiveness gain for borrowings, impairment loss for lendings)."""

    try:

        data = await loan_service.write_off_loan(

            organization_id,

            loan_id=uuid.UUID(str(kw["loan_id"])),

            write_off_date=kw.get("write_off_date") or date.today().isoformat(),

            reason=kw.get("reason"),

        )

    except ValueError as exc:

        return ToolResult(tool_name="write_off_loan", success=False, error=str(exc))

    return ToolResult(tool_name="write_off_loan", success=True, data=data)







register("record_loan_restructure", handler=_record_loan_restructure, read_only=False,

         contract=contract_from_callable(loan_service.restructure_loan),

         args_model=RecordLoanRestructureArgs,

         description="Restructure a loan: re-amortize the UNPAID future installments from a new first_payment_date under new tenure/frequency/rate/method terms. Paid or partial installments are never touched and NO journal posts (a restructure changes future terms, not the ledger balance); the change is recorded in the loan's restructure audit trail with old and new terms plus the reason")

register("write_off_loan", handler=_write_off_loan, read_only=False,

         contract=contract_from_callable(loan_service.write_off_loan),

         args_model=WriteOffLoanArgs,

         description="Write off a loan's real remaining principal with a proper segregated journal: a BORROWED loan posts Dr Loan ledger / Cr Loan Forgiveness Gain (Other Income); a GIVEN loan posts Dr Loan Impairment Loss (Other Expenses) / Cr Loan receivable. Unpaid installments are waived, status flips to WRITTEN_OFF, and every line carries the loan narration. Use only with explicit owner confirmation of the reason")





# Reporting

register("get_general_ledger", handler=_get_general_ledger, read_only=True, args_model=GetGeneralLedgerArgs, description="Get general ledger")

register("get_trial_balance", handler=_get_trial_balance, read_only=True, args_model=GetTrialBalanceArgs, description="Get trial balance")

register("get_profit_loss", handler=_get_profit_loss, read_only=True, args_model=GetProfitLossArgs, description="Get the multi-step profit & loss statement: Operating Revenue less Cost of Sales = Gross Profit, less Operating Expenses (Administrative / Selling & Marketing / Distribution / Other Operating) = Operating Profit, then plus Other Income, less Finance Costs and Tax Expense = Net Profit. Returns rows (flat per-account) and statement (sections + subtotals)")

register("get_balance_sheet", handler=_get_balance_sheet, read_only=True, args_model=GetBalanceSheetArgs, description="Get balance sheet")

register("get_cash_flow", handler=_get_cash_flow, read_only=True, args_model=GetCashFlowArgs, description="Get cash flow data")

register("list_expenses", handler=_list_expenses, read_only=True, args_model=ListExpensesArgs, description="List recorded expenses with dates, payees and totals (supports from_date/to_date)")

register("generate_report", handler=_generate_report, read_only=True, args_model=GenerateReportArgs, description="Generate a custom report")



# Project

register("create_project", handler=_create_project, read_only=False, contract=contract_from_callable(project_service.create), args_model=CreateProjectArgs, description="Create a project")

register("get_project", handler=_get_project, read_only=True, args_model=GetProjectArgs, description="Get project details")

register("get_project_profitability", handler=_get_project_profitability, read_only=True, args_model=GetProjectProfitabilityArgs, description="Get project profitability")



# Quotation

register("create_purchase_order", handler=_create_purchase_order, read_only=False, args_model=CreatePurchaseOrderArgs, description="Create a purchase order or vendor quotation / RFQ with status 'RFQ' or 'ORDERED'. Line items require description, quantity, and unit_price.")
register("get_purchase_order", handler=_get_purchase_order, read_only=True, args_model=GetPurchaseOrderArgs, description="Get purchase order or vendor quotation details.")
register("create_quotation", handler=_create_quotation, read_only=False, args_model=CreateQuotationArgs, description="Create a sales quotation")

register("convert_quotation", handler=_convert_quotation, read_only=False, contract=contract_from_callable(quotation_service.convert_quotation), args_model=ConvertQuotationArgs, description="Convert an accepted quotation into a sales invoice: creates the invoice linked to the source quotation, posts the receivable journal, and marks the quotation CONVERTED (double conversion is refused)")



# Credit Note

# Credit Note — contract mirrors the record_customer_receipt pattern: the

# signature-derived gate advertises `invoice_number->invoice_id` to the

# reasoning prompt and lets the declared alias pass validation (resolution

# itself is DECLARED_REFERENCES, plan_materialization).

register("create_credit_note", handler=_create_credit_note, read_only=False, contract=contract_from_callable(credit_note_service.create_credit_note), args_model=CreateCreditNoteArgs, description="Create a credit note")



# Purchase Return

register("create_purchase_return", handler=_create_purchase_return, read_only=False, args_model=CreatePurchaseReturnArgs, description="Create a purchase return")



# Expense Payment

register("record_expense_payment", handler=_record_expense_payment, read_only=False, args_model=RecordExpensePaymentArgs, description="Record payment for an expense or bill")



# ===================================================================

# PRODUCT CATALOG (item resolution — NO stock ledger exists in the DB)

# ===================================================================



async def _search_product(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await product_service.search(organization_id, query=kw.get("query", ""), limit=kw.get("limit", 25))

    return ToolResult(tool_name="search_product", success=True, data=data)



async def _get_inventory_status(organization_id: uuid.UUID, **kw) -> ToolResult:

    """Get current inventory valuation, stock on hand, inward received, and outward issued."""

    from app.services import inventory_service

    product_name = kw.get("product_name") or kw.get("name") or kw.get("query")

    only_low_stock = bool(kw.get("only_low_stock") or kw.get("out_of_stock") or False)

    data = await inventory_service.get_inventory_status_summary(

        organization_id,

        product_name=str(product_name).strip() if product_name else None,

        only_low_stock=only_low_stock,

    )

    return ToolResult(tool_name="get_inventory_status", success=True, data=data)



async def _create_product(organization_id: uuid.UUID, **kw) -> ToolResult:
    if "sales_price" in kw and "unit_price" not in kw:
        kw["unit_price"] = kw.pop("sales_price")
    if "cost_price" in kw and ("unit_price" not in kw or kw["unit_price"] is None or kw["unit_price"] == 0):
        # In procurement contexts, cost is the purchase price; default unit_price to cost_price to avoid asking for a sales price
        kw["unit_price"] = kw["cost_price"]
    elif "unit_price" in kw and "cost_price" not in kw:
        # Default cost_price to unit_price if omitted
        kw["cost_price"] = kw["unit_price"]
    if "product_name" in kw and "name" not in kw:
        kw["name"] = kw.pop("product_name")

    data = await product_service.create(organization_id, **kw)

    return ToolResult(tool_name="create_product", success=True, data=data)



async def _search_service(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await service_service.search(organization_id, query=kw.get("query", ""), limit=kw.get("limit", 25))

    return ToolResult(tool_name="search_service", success=True, data=data)



async def _create_service(organization_id: uuid.UUID, **kw) -> ToolResult:

    if "sales_price" in kw and "standard_rate" not in kw:
        kw["standard_rate"] = kw.pop("sales_price")
    if "service_name" in kw and "name" not in kw:
        kw["name"] = kw.pop("service_name")

    data = await service_service.create(organization_id, **kw)

    return ToolResult(tool_name="create_service", success=True, data=data)



# ===================================================================

# FIXED ASSET LIFECYCLE (acquisition → depreciation → disposal/sale)

# ===================================================================




async def _update_product(organization_id: uuid.UUID, **kw) -> ToolResult:
    product_id = kw.get("product_id")
    if not product_id and kw.get("name"):
        existing = await product_service.search(organization_id, query=kw["name"], limit=5)
        for p in existing:
            if p.get("name", "").lower() == kw["name"].lower():
                product_id = p["id"]
                break
    if not product_id:
        return ToolResult(tool_name="update_product", success=False, error="Product not found or product_id required.")
    pid = uuid.UUID(str(product_id))
    changes = {k: v for k, v in kw.items() if k not in ("product_id",)}
    data = await product_service.update(organization_id, product_id=pid, **changes)
    return ToolResult(tool_name="update_product", success=True, data=data)


async def _delete_product(organization_id: uuid.UUID, **kw) -> ToolResult:
    product_id = kw.get("product_id")
    if not product_id and kw.get("name"):
        existing = await product_service.search(organization_id, query=kw["name"], limit=5)
        for p in existing:
            if p.get("name", "").lower() == kw["name"].lower():
                product_id = p["id"]
                break
    if not product_id:
        return ToolResult(tool_name="delete_product", success=False, error="Product not found or product_id required.")
    pid = uuid.UUID(str(product_id))
    try:
        await product_service.delete(organization_id, product_id=pid)
        return ToolResult(tool_name="delete_product", success=True, data={"deleted": True, "product_id": str(pid)})
    except ValueError as ve:
        await product_service.set_active(organization_id, product_id=pid, active=False)
        return ToolResult(tool_name="delete_product", success=True, data={"deactivated": True, "product_id": str(pid), "message": str(ve)})


async def _update_service(organization_id: uuid.UUID, **kw) -> ToolResult:
    service_id = kw.get("service_id")
    if not service_id and kw.get("name"):
        existing = await service_service.search(organization_id, query=kw["name"], limit=5)
        for s in existing:
            if s.get("name", "").lower() == kw["name"].lower():
                service_id = s["id"]
                break
    if not service_id:
        return ToolResult(tool_name="update_service", success=False, error="Service not found or service_id required.")
    sid = uuid.UUID(str(service_id))
    changes = {k: v for k, v in kw.items() if k not in ("service_id",)}
    data = await service_service.update(organization_id, service_id=sid, **changes)
    return ToolResult(tool_name="update_service", success=True, data=data)


async def _delete_service(organization_id: uuid.UUID, **kw) -> ToolResult:
    service_id = kw.get("service_id")
    if not service_id and kw.get("name"):
        existing = await service_service.search(organization_id, query=kw["name"], limit=5)
        for s in existing:
            if s.get("name", "").lower() == kw["name"].lower():
                service_id = s["id"]
                break
    if not service_id:
        return ToolResult(tool_name="delete_service", success=False, error="Service not found or service_id required.")
    sid = uuid.UUID(str(service_id))
    try:
        await service_service.delete(organization_id, service_id=sid)
        return ToolResult(tool_name="delete_service", success=True, data={"deleted": True, "service_id": str(sid)})
    except ValueError as ve:
        await service_service.set_active(organization_id, service_id=sid, active=False)
        return ToolResult(tool_name="delete_service", success=True, data={"deactivated": True, "service_id": str(sid), "message": str(ve)})


async def _search_fixed_asset(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await fixed_asset_service.search(organization_id, query=kw.get("query", ""), limit=kw.get("limit", 25))

    return ToolResult(tool_name="search_fixed_asset", success=True, data=data)



async def _get_fixed_asset(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await fixed_asset_service.get(organization_id, asset_id=uuid.UUID(kw["asset_id"]))

    return ToolResult(tool_name="get_fixed_asset", success=True, data=data)



async def _register_fixed_asset(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await fixed_asset_service.register_asset(organization_id, **kw)

    return ToolResult(tool_name="register_fixed_asset", success=True, data=data)



async def _dispose_fixed_asset(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await fixed_asset_service.dispose_asset(organization_id, **kw)

    return ToolResult(tool_name="dispose_fixed_asset", success=True, data=data)



async def _record_asset_depreciation(organization_id: uuid.UUID, **kw) -> ToolResult:

    data = await fixed_asset_service.record_depreciation(organization_id, **kw)

    return ToolResult(tool_name="record_asset_depreciation", success=True, data=data)



# Product catalog

register("search_product", handler=_search_product, read_only=True, args_model=SearchProductArgs, description="Search the product catalog by name (empty result = no product exists yet)")

register("get_inventory_status", handler=_get_inventory_status, read_only=True, args_model=GetInventoryStatusArgs, description="Get current inventory valuation, quantities on hand, inward received, and outward issued stock across catalogue products")

register("create_product", handler=_create_product, read_only=False, contract=contract_from_callable(product_service.create), args_model=CreateProductArgs, description="Create a catalog product (catalog only — the ERP has no stock-quantity ledger). Set is_stock_tracked=true ONLY when the user explicitly answered the inventory question confirming resale stock — never infer it")
register("update_product", handler=_update_product, read_only=False, live_target=product_service.update, args_model=UpdateProductArgs, description="Update an existing product in the catalog (unit_price, cost_price, description, name, is_stock_tracked)")
register("delete_product", handler=_delete_product, read_only=False, args_model=DeleteProductArgs, description="Delete a product from the catalog, or deactivate it if documents already reference it")



# Service catalog

register("search_service", handler=_search_service, read_only=True, args_model=SearchServiceArgs, description="Search the service catalog by name (empty result = no service exists yet)")

register("create_service", handler=_create_service, read_only=False, contract=contract_from_callable(service_service.create), args_model=CreateServiceArgs, description="Create a catalog service (billing unit HOUR/DAY/MONTH/FIXED/ITEM — services never involve stock or assets)")
register("update_service", handler=_update_service, read_only=False, live_target=service_service.update, args_model=UpdateServiceArgs, description="Update an existing service in the catalog (standard_rate, description, name, billing_unit)")
register("delete_service", handler=_delete_service, read_only=False, args_model=DeleteServiceArgs, description="Delete a service from the catalog, or deactivate it if documents already reference it")



# Fixed asset lifecycle

register("search_fixed_asset", handler=_search_fixed_asset, read_only=True, args_model=SearchFixedAssetArgs, description="Search registered fixed assets by name or code (empty result = asset not registered)")

register("get_fixed_asset", handler=_get_fixed_asset, read_only=True, args_model=GetFixedAssetArgs, description="Get fixed asset details by id")

register("register_fixed_asset", handler=_register_fixed_asset, read_only=False, contract=contract_from_callable(fixed_asset_service.register_asset), args_model=RegisterFixedAssetArgs, description="Acquire and capitalise a fixed asset: creates the asset record and posts the acquisition journal (Dr asset / Cr cash-bank or payable). Account is EXACTLY ONE of asset_account_id (a fitting ledger already exists — reuse it) or asset_account_name (NONE exists — create it first with a descriptive name, e.g. 'Building - Model Town', then pin it here)")

register("dispose_fixed_asset", handler=_dispose_fixed_asset, read_only=False, contract=contract_from_callable(fixed_asset_service.dispose_asset), args_model=DisposeFixedAssetArgs, description="Dispose of / sell / write off a fixed asset: removes cost and accumulated depreciation, records proceeds and any gain or loss via a posted journal")

register("record_asset_depreciation", handler=_record_asset_depreciation, read_only=False, contract=contract_from_callable(fixed_asset_service.record_depreciation), args_model=RecordAssetDepreciationArgs, description="Record asset depreciation: posts the depreciation journal and updates accumulated depreciation and book value")







# ===================================================================

# FINANCIAL HEALTH SCORING

# ===================================================================



async def _calculate_health(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.health_service import calculate_health

    data = await calculate_health(organization_id)

    return ToolResult(tool_name="calculate_health", success=True, data=data)



async def _get_health(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.health_service import get_latest_snapshot, get_history

    latest = await get_latest_snapshot(organization_id)

    history = await get_history(organization_id)

    return ToolResult(tool_name="get_health", success=True, data={"latest": latest, "history": history})



register("calculate_health", handler=_calculate_health, read_only=False, args_model=CalculateHealthArgs, description="Calculate financial health score")

register("get_health", handler=_get_health, read_only=True, args_model=GetHealthArgs, description="Get financial health history")





# ===================================================================

# RECURRING TRANSACTIONS

# ===================================================================



async def _create_recurring_template(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.recurring_service import create_template

    data = await create_template(organization_id=organization_id, **kw)

    return ToolResult(tool_name="create_recurring_template", success=True, data=data)



async def _get_recurring_templates(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.recurring_service import list_templates

    data = await list_templates(

        organization_id, status=kw.get("status"), limit=kw.get("limit", 100)

    )

    return ToolResult(tool_name="get_recurring_templates", success=True, data=data)



async def _get_recurring_template(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.recurring_service import get_template

    data = await get_template(

        organization_id, template_id=uuid.UUID(str(kw["template_id"]))

    )

    return ToolResult(tool_name="get_recurring_template", success=True, data=data)



async def _update_recurring_template(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.recurring_service import set_status

    data = await set_status(

        organization_id=organization_id,

        template_id=uuid.UUID(str(kw["template_id"])),

        status=str(kw["status"]),

    )

    return ToolResult(tool_name="update_recurring_template", success=True, data=data)



async def _generate_recurring(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.recurring_service import generate_due

    data = await generate_due(organization_id, as_of=kw.get("as_of"))

    return ToolResult(tool_name="generate_recurring", success=True, data=data)



async def _get_recurring_executions(organization_id: uuid.UUID, **kw) -> ToolResult:

    from app.services.recurring_service import list_executions

    data = await list_executions(

        organization_id,

        template_id=uuid.UUID(str(kw["template_id"])) if kw.get("template_id") else None,

        limit=kw.get("limit", 100),

    )

    return ToolResult(tool_name="get_recurring_executions", success=True, data=data)



register("create_recurring_template", handler=_create_recurring_template, read_only=False, live_target="app.services.recurring_service:create_template", args_model=CreateRecurringTemplateArgs, description="Create a recurring transaction template (balanced journal lines + frequency + next due date)")

register("get_recurring_templates", handler=_get_recurring_templates, read_only=True, args_model=GetRecurringTemplatesArgs, description="List recurring transaction templates (optionally filter by status)")

register("get_recurring_template", handler=_get_recurring_template, read_only=True, args_model=GetRecurringTemplateArgs, description="Get a single recurring transaction template")

register("update_recurring_template", handler=_update_recurring_template, read_only=False, args_model=UpdateRecurringTemplateArgs, description="Pause / resume / complete / cancel a recurring template")

register("generate_recurring", handler=_generate_recurring, read_only=False, args_model=GenerateRecurringArgs, description="Generate journal entries for every due recurring template (draft unless auto_post); advances next due dates")

register("get_recurring_executions", handler=_get_recurring_executions, read_only=True, args_model=GetRecurringExecutionsArgs, description="List recurring executions (generated/failed journal runs)")


# ===================================================================
# UNIVERSAL DOCUMENT STATUS UPDATE (Single & Bulk)
# ===================================================================
async def _update_document_status(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.tools.document_status_tools import update_document_status
    return await update_document_status(organization_id=organization_id, **kw)

register(
    "update_document_status",
    handler=_update_document_status,
    read_only=False,
    live_target="app.tools.document_status_tools:update_document_status",
    args_model=UpdateDocumentStatusArgs,
    description="Update status of single or bulk documents across all modules (purchase_bill, purchase_order, invoice, quotation, product) with verification audit table.",
)
# ===================================================================
# TAX PROFILE TOOLS
# ===================================================================
async def _get_organization_tax_profile(organization_id: uuid.UUID, **kw) -> ToolResult:
    profile = await tax_service.get_organization_tax_profile(organization_id)
    return ToolResult(tool_name="get_organization_tax_profile", success=True, data=profile)

async def _set_organization_tax_profile(organization_id: uuid.UUID, **kw) -> ToolResult:
    profile = await tax_service.set_organization_tax_profile(
        organization_id=organization_id,
        is_sales_tax_registered=kw.get("is_sales_tax_registered"),
        tax_authority=kw.get("tax_authority"),
        default_tax_pricing=kw.get("default_tax_pricing"),
        sales_tax_rate=kw.get("sales_tax_rate"),
    )
    return ToolResult(tool_name="set_organization_tax_profile", success=True, data=profile)

register(
    "get_organization_tax_profile",
    handler=_get_organization_tax_profile,
    read_only=True,
    args_model=GetOrganizationTaxProfileArgs,
    description="Get the organization's tax profile: whether registered for sales tax, tax authority (FBR, PRA, SRB, KPRA, BRA), default tax pricing mode (exclusive, inclusive, exempt), and configured sales tax rate.",
)

register(
    "set_organization_tax_profile",
    handler=_set_organization_tax_profile,
    read_only=False,
    contract=contract_from_callable(tax_service.set_organization_tax_profile),
    args_model=SetOrganizationTaxProfileArgs,
    description="Configure organization's tax profile: set is_sales_tax_registered (bool), tax_authority ('FBR', 'PRA', 'SRB', 'KPRA', 'BRA'), default_tax_pricing ('exclusive', 'inclusive', 'exempt'), and sales_tax_rate (e.g. 18.0).",
)


# ===================================================================
# LEAVE & ATTENDANCE POLICY TOOLS
# ===================================================================
async def _get_organization_leave_policy(organization_id: uuid.UUID, **kw) -> ToolResult:
    policy = await payroll_service.get_organization_leave_policy(organization_id)
    return ToolResult(tool_name="get_organization_leave_policy", success=True, data=policy)

async def _set_organization_leave_policy(organization_id: uuid.UUID, **kw) -> ToolResult:
    policy = await payroll_service.set_organization_leave_policy(
        organization_id=organization_id,
        monthly_allowed_leaves=kw.get("monthly_allowed_leaves"),
        annual_allowed_leaves=kw.get("annual_allowed_leaves"),
        standard_working_days=kw.get("standard_working_days"),
    )
    return ToolResult(tool_name="set_organization_leave_policy", success=True, data=policy)

register(
    "get_organization_leave_policy",
    handler=_get_organization_leave_policy,
    read_only=True,
    args_model=GetOrganizationLeavePolicyArgs,
    description="Get the organization's leave and payroll calculation policy: monthly allowed leaves (e.g. 2 days), annual allowed leaves (e.g. 27 days), and standard working days per month (e.g. 30 days).",
)

register(
    "set_organization_leave_policy",
    handler=_set_organization_leave_policy,
    read_only=False,
    contract=contract_from_callable(payroll_service.set_organization_leave_policy),
    args_model=SetOrganizationLeavePolicyArgs,
    description="Configure organization's leave policy for payroll: set monthly_allowed_leaves (int), annual_allowed_leaves (int), and standard_working_days (int). Employees with absences <= monthly_allowed_leaves receive full salary; excess days are deducted at 1/standard_working_days.",
)


# ===================================================================
# REAL-TIME LIVE ENDPOINT & CAPABILITY DISCOVERY
# ===================================================================
def _capability_matches(query: str, *fields: str) -> bool:
    if not query:
        return True
    hay = " ".join(str(f or "").replace("_", " ").lower() for f in fields)
    q_norm = query.replace("_", " ").strip().lower()
    if q_norm in hay:
        return True
    tokens = [t for t in q_norm.split() if len(t) >= 2]
    if not tokens:
        return True
    for tok in tokens:
        stem = tok[:-1] if len(tok) > 3 and tok.endswith("s") else tok
        if tok not in hay and stem not in hay:
            return False
    return True


async def _discover_erp_capabilities(organization_id: uuid.UUID, **kw) -> ToolResult:
    """Inspect live registered ERP tools, parameter schemas, modules, and HTTP endpoints in real time."""
    query = str(kw.get("query") or kw.get("section") or kw.get("task") or "").strip().lower()
    include_routes = bool(kw.get("include_http_routes", True))

    matched_tools = []
    for slug in sorted(_TOOL_REGISTRY.keys()):
        entry = _TOOL_REGISTRY[slug]
        desc = str(entry.get("description") or "")
        if not _capability_matches(query, slug, desc):
            continue
        live = derive_live_parameter_schema(slug)
        matched_tools.append({
            "slug": slug,
            "read_only": bool(entry.get("read_only")),
            "description": desc[:240],
            "parameters": sorted(live["properties"].keys()),
            "required": live["required"],
        })

    from app.erp_endpoints import ERP_MODULES
    modules = {}
    for mod_key, mod_info in ERP_MODULES.items():
        if _capability_matches(
            query,
            mod_key,
            mod_info.get("label", ""),
            mod_info.get("description", ""),
            " ".join(mod_info.get("tasks", [])),
        ):
            modules[mod_key] = mod_info

    http_routes = []
    if include_routes:
        try:
            from app.main import app as fastapi_app
            for route in getattr(fastapi_app, "routes", []):
                path = getattr(route, "path", "")
                if not path.startswith("/api/"):
                    continue
                methods = sorted(m for m in (getattr(route, "methods", None) or []) if m not in ("HEAD", "OPTIONS"))
                name = getattr(route, "name", "") or ""
                if not _capability_matches(query, path, name):
                    continue
                http_routes.append({"methods": methods, "path": path, "name": name})
        except Exception:
            pass

    return ToolResult(
        tool_name="discover_erp_capabilities",
        success=True,
        data={
            "total_registered_tools": len(_TOOL_REGISTRY),
            "tools": matched_tools[:60],
            "modules": modules,
            "http_routes": http_routes[:60],
        },
    )


register(
    "discover_erp_capabilities",
    handler=_discover_erp_capabilities,
    read_only=True,
    args_model=DiscoverErpCapabilitiesArgs,
    description="Real-time live discovery of all registered ERP tools, their latest Python parameter schemas, ERP modules/sections, and live FastAPI HTTP endpoints filtered by section/task query.",
)


# ===================================================================
# IFRS / IAS AGENTIC COA RESOLVER & SUB-LEDGER TOOLS (MIGRATION 111)
# ===================================================================


class EnsureIfrsAccountsArgs(BaseModel):
    account_keys: Optional[List[str]] = Field(
        default=None,
        description="Canonical IFRS account keys to ensure exist (e.g. revaluation_surplus, biological_assets, rou_asset, lease_liability, provision_liability, contract_liability).",
    )
    scenario_key: Optional[str] = Field(
        default=None,
        description="IFRS RAG scenario_key to automatically resolve all required ledger accounts for.",
    )
    create_missing: bool = Field(
        default=True,
        description="When true, creates any missing IFRS parent section heading and postable leaf account.",
    )


class RevalueFixedAssetArgs(BaseModel):
    asset_id: Optional[str] = Field(default=None, description="UUID of the fixed asset.")
    asset_name: Optional[str] = Field(default=None, description="Name or code of the fixed asset.")
    new_fair_value: float = Field(..., description="New appraised fair value under IAS 16.31.")
    transaction_date: Optional[str] = Field(default=None, description="Revaluation date (YYYY-MM-DD).")
    notes: Optional[str] = Field(default=None, description="Valuer reference or notes.")


class ImpairFixedAssetArgs(BaseModel):
    asset_id: Optional[str] = Field(default=None, description="UUID of the fixed asset.")
    asset_name: Optional[str] = Field(default=None, description="Name or code of the fixed asset.")
    recoverable_amount: float = Field(..., description="Higher of FVLCD and VIU under IAS 36.18.")
    transaction_date: Optional[str] = Field(default=None, description="Impairment date (YYYY-MM-DD).")
    cgu_name: Optional[str] = Field(default=None, description="Optional Cash-Generating Unit name.")
    notes: Optional[str] = Field(default=None, description="Impairment indicator or notes.")


class RecordIfrsSubledgerEntryArgs(BaseModel):
    table: str = Field(..., description="Target sub-ledger table: biological_assets, leases, provisions, or contract_balances.")
    payload: Dict[str, Any] = Field(..., description="Schema-validated column values for the sub-ledger row.")
    auto_provision_accounts: bool = Field(default=True, description="Automatically create required IFRS GL accounts if missing.")


class RecordFinancialDisclosureArgs(BaseModel):
    standard: str = Field(..., description="IFRS/IAS standard code e.g. 'IAS 10', 'IAS 37', 'IAS 41'.")
    disclosure_type: str = Field(..., description="NON_ADJUSTING_EVENT, CONTINGENT_LIABILITY, CONTINGENT_ASSET, GOING_CONCERN, FAIR_VALUE_NOTE, ESTIMATE_CHANGE, or OTHER.")
    title: str = Field(..., description="Short disclosure title.")
    description: str = Field(..., description="Plain-English note disclosure text.")
    reporting_period_end: Optional[str] = Field(default=None, description="YYYY-MM-DD reporting period end.")
    event_date: Optional[str] = Field(default=None, description="YYYY-MM-DD event date.")
    estimated_amount: Optional[float] = Field(default=None, description="Estimated financial effect if known.")
    is_material: bool = Field(default=True, description="Whether the event is material.")
    journal_entry_id: Optional[str] = Field(default=None, description="Optional linked journal UUID.")


async def _ensure_ifrs_accounts(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import ifrs_coa_resolver

    data = await ifrs_coa_resolver.ensure_ifrs_accounts(organization_id, **kw)
    return ToolResult(tool_name="ensure_ifrs_accounts", success=True, data=data)


async def _revalue_fixed_asset(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import ifrs_subledger_service

    data = await ifrs_subledger_service.revalue_fixed_asset(organization_id, **kw)
    return ToolResult(tool_name="revalue_fixed_asset", success=True, data=data)


async def _impair_fixed_asset(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import ifrs_subledger_service

    data = await ifrs_subledger_service.impair_fixed_asset(organization_id, **kw)
    return ToolResult(tool_name="impair_fixed_asset", success=True, data=data)


async def _record_ifrs_subledger_entry(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import ifrs_subledger_service

    data = await ifrs_subledger_service.record_ifrs_subledger_entry(organization_id, **kw)
    return ToolResult(tool_name="record_ifrs_subledger_entry", success=True, data=data)


async def _record_financial_disclosure(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import ifrs_subledger_service

    data = await ifrs_subledger_service.record_financial_disclosure(organization_id, **kw)
    return ToolResult(tool_name="record_financial_disclosure", success=True, data=data)


register(
    "ensure_ifrs_accounts",
    handler=_ensure_ifrs_accounts,
    read_only=False,
    args_model=EnsureIfrsAccountsArgs,
    description="Agentic dependency resolver: checks the org COA and auto-creates missing IFRS/IAS parent section headings and leaf postable accounts (tagged with statement_section and ifrs_tag) for IAS 16, IAS 36, IAS 41, IAS 2, IFRS 16, IFRS 15, IAS 37, and IAS 20.",
)
register(
    "revalue_fixed_asset",
    handler=_revalue_fixed_asset,
    read_only=False,
    args_model=RevalueFixedAssetArgs,
    description="Revalue a fixed asset under IAS 16.39-40: auto-provisions Revaluation Surplus (OCI_EQUITY) / Deficit accounts if missing, posts balanced GL journal, logs asset_transactions(REVALUATION), and updates fixed_assets.",
)
register(
    "impair_fixed_asset",
    handler=_impair_fixed_asset,
    read_only=False,
    args_model=ImpairFixedAssetArgs,
    description="Record an IAS 36 impairment loss (OCI revaluation surplus first, excess to P&L): auto-provisions Accumulated Impairment & Impairment Loss accounts, posts balanced GL journal, logs asset_transactions(IMPAIRMENT), and updates fixed_assets.",
)
register(
    "record_ifrs_subledger_entry",
    handler=_record_ifrs_subledger_entry,
    read_only=False,
    args_model=RecordIfrsSubledgerEntryArgs,
    description="Insert a schema-validated sub-ledger row into biological_assets (IAS 41), leases (IFRS 16), provisions (IAS 37), or contract_balances (IFRS 15), auto-provisioning required IFRS GL accounts.",
)
register(
    "record_financial_disclosure",
    handler=_record_financial_disclosure,
    read_only=False,
    args_model=RecordFinancialDisclosureArgs,
    description="Record an IAS 10 non-adjusting event, IAS 37 contingent liability/asset, or IAS 41.54 disclosure note in financial_disclosures.",
)


# ---------------------------------------------------------------------------
# E-Invoicing Onboarding & FBR / PRAL Submission Tools (Vault-encrypted)
# ---------------------------------------------------------------------------
class GetEinvoicingStatusArgs(BaseModel):
    pass


class ConfigureEinvoicingArgs(BaseModel):
    provider: str = Field(
        default="FBR_PRAL_DI",
        description="Integration method: 'FBR_PRAL_DI' (direct FBR/PRAL Digital Invoicing), 'LICENSED_INTEGRATOR' (custom HTTPS intermediary API), or 'FBR_TIER1_POS' (retail Tier-1 POS with POS ID).",
    )
    environment: str = Field(
        default="SANDBOX",
        description="Target environment: 'SANDBOX' (recommended for initial testing) or 'PRODUCTION'.",
    )
    seller_ntn_cnic: str = Field(
        ...,
        description="Seller NTN or CNIC registered with FBR (e.g. '1234567-8').",
    )
    seller_business_name: str = Field(
        ...,
        description="Registered legal business name as listed on FBR IRIS.",
    )
    seller_province: str = Field(
        ...,
        description="Registered province (Punjab, Sindh, Khyber Pakhtunkhwa, Balochistan, Islamabad Capital Territory, Gilgit-Baltistan, Azad Jammu and Kashmir).",
    )
    seller_address: str = Field(
        ...,
        description="Registered business address (street and city).",
    )
    seller_strn: Optional[str] = Field(default=None, description="Optional seller STRN.")
    api_base_url: Optional[str] = Field(
        default=None,
        description="Required HTTPS base URL when provider='LICENSED_INTEGRATOR' (no private/localhost URLs).",
    )
    pos_id: Optional[str] = Field(
        default=None,
        description="Required assigned POS ID when provider='FBR_TIER1_POS'.",
    )
    default_scenario_id: Optional[str] = Field(
        default="SN001",
        description="Sandbox scenario ID (e.g. 'SN001').",
    )
    bearer_token: Optional[str] = Field(
        default=None,
        description="FBR/PRAL Bearer security token or integrator API key (stored encrypted in Supabase Vault, never echoed back).",
    )
    certificate_pem: Optional[str] = Field(
        default=None,
        description="Optional PEM client certificate content (max 64 KB, stored encrypted in Vault).",
    )
    certificate_base64: Optional[str] = Field(
        default=None,
        description="Optional base64-encoded .pem/.crt/.pfx client certificate (max 64 KB, stored encrypted in Vault).",
    )
    cert_filename: Optional[str] = Field(default=None, description="Optional certificate filename.")
    private_key_pem: Optional[str] = Field(
        default=None,
        description="Optional PEM private key paired with the certificate (stored encrypted in Vault).",
    )
    auto_submit: bool = Field(
        default=False,
        description="Whether finalized invoices should auto-submit to FBR (default False: manual submit per invoice first).",
    )
    verify_now: bool = Field(
        default=True,
        description="Run live provider handshake check immediately after encrypting credentials in Vault.",
    )


class TestEinvoicingConnectionArgs(BaseModel):
    pass


class DisconnectEinvoicingArgs(BaseModel):
    pass


class SubmitInvoiceToFbrArgs(BaseModel):
    invoice_id: Optional[str] = Field(default=None, description="UUID of the finalized sales invoice to submit.")
    invoice_number: Optional[str] = Field(default=None, description="Invoice number (e.g. 'INV-000001') if invoice_id is not known.")


async def _get_einvoicing_status(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import einvoicing_service

    data = await einvoicing_service.get_einvoicing_status(organization_id)
    return ToolResult(tool_name="get_einvoicing_status", success=True, data=data)


async def _configure_einvoicing(
    organization_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
    **kw,
) -> ToolResult:
    from app.services import einvoicing_service

    data = await einvoicing_service.connect_einvoicing(
        organization_id,
        payload=kw,
        user_id=user_id,
        verify_now=bool(kw.get("verify_now", True)),
    )
    return ToolResult(tool_name="configure_einvoicing", success=True, data=data)


async def _test_einvoicing_connection(organization_id: uuid.UUID, **kw) -> ToolResult:
    from app.services import einvoicing_service

    data = await einvoicing_service.test_einvoicing_connection(organization_id)
    return ToolResult(tool_name="test_einvoicing_connection", success=bool(data.get("ok")), data=data)


async def _disconnect_einvoicing(
    organization_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
    **kw,
) -> ToolResult:
    from app.services import einvoicing_service

    data = await einvoicing_service.disconnect_einvoicing(organization_id, user_id=user_id)
    return ToolResult(tool_name="disconnect_einvoicing", success=True, data=data)


async def _submit_invoice_to_fbr(
    organization_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
    invoice_id: Optional[str] = None,
    invoice_number: Optional[str] = None,
    **kw,
) -> ToolResult:
    from app.database import fetch_one
    from app.services import einvoicing_service

    resolved_id: Optional[uuid.UUID] = None
    if invoice_id:
        resolved_id = uuid.UUID(str(invoice_id))
    elif invoice_number:
        row = await fetch_one(
            "invoices",
            filters={"organization_id": str(organization_id), "invoice_number": str(invoice_number).strip()},
        )
        if not row or not row.get("id"):
            raise ValueError(f"Invoice '{invoice_number}' not found.")
        resolved_id = uuid.UUID(str(row["id"]))
    else:
        raise ValueError("Provide invoice_id or invoice_number to submit to FBR.")

    data = await einvoicing_service.submit_invoice_to_fbr(
        organization_id,
        invoice_id=resolved_id,
        user_id=user_id,
    )
    return ToolResult(
        tool_name="submit_invoice_to_fbr",
        success=bool(data.get("ok") or data.get("already_submitted")),
        data=data,
    )


register(
    "get_einvoicing_status",
    handler=_get_einvoicing_status,
    read_only=True,
    args_model=GetEinvoicingStatusArgs,
    description="Check the organization's FBR e-invoicing onboarding state (provider, environment, status, masked token_last4, cert fingerprint, last_verified_at, last_error). Never returns raw secrets. Call this first when a user asks to link, check, or troubleshoot FBR e-invoicing.",
)
register(
    "configure_einvoicing",
    handler=_configure_einvoicing,
    read_only=False,
    args_model=ConfigureEinvoicingArgs,
    description="Link or update this organization for live FBR e-invoicing by encrypting credentials in Supabase Vault and running a live handshake check. BEFORE calling this tool, confirm with the user: (1) integration method (FBR_PRAL_DI direct, LICENSED_INTEGRATOR custom HTTPS API, or FBR_TIER1_POS), (2) SANDBOX vs PRODUCTION, (3) seller NTN/CNIC, legal business name, province, address, optional STRN, (4) required bearer_token/api_key (plus api_base_url for LICENSED_INTEGRATOR or pos_id for FBR_TIER1_POS), and optional certificate. Also mention they can enter secrets securely in Settings > FBR E-Invoicing Onboarding if they prefer not to paste tokens in chat.",
)
register(
    "test_einvoicing_connection",
    handler=_test_einvoicing_connection,
    read_only=False,
    args_model=TestEinvoicingConnectionArgs,
    description="Re-verify the organization's already-stored encrypted FBR e-invoicing credentials live without re-entering tokens.",
)
register(
    "disconnect_einvoicing",
    handler=_disconnect_einvoicing,
    read_only=False,
    args_model=DisconnectEinvoicingArgs,
    description="Disconnect the organization from FBR e-invoicing and permanently wipe all stored encrypted tokens, certificates, and private keys from Supabase Vault.",
)
register(
    "submit_invoice_to_fbr",
    handler=_submit_invoice_to_fbr,
    read_only=False,
    args_model=SubmitInvoiceToFbrArgs,
    description="Submit a finalized (non-draft, non-void) sales invoice by invoice_id or invoice_number to the organization's linked FBR/PRAL Digital Invoicing or Licensed Integrator API and save the FBR invoice number and QR payload.",
)
