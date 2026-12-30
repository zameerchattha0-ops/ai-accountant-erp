"""One-time organization e-invoicing onboarding & FBR/PRAL DI integration.

Supports:
  1. FBR_PRAL_DI: Direct FBR / PRAL Digital Invoicing API (Bearer token + optional client cert)
  2. FBR_TIER1_POS: FBR Tier-1 POS fiscalization profile (requires POS ID)
  3. LICENSED_INTEGRATOR: Authorized intermediary HTTPS API (custom base URL + API key)

Security invariants:
  - Raw API tokens, client certificates, and private keys are NEVER stored in
    public tables and NEVER returned in API responses or logs.
  - All secret material is stored encrypted in Supabase Vault via service-role-only
    SECURITY DEFINER RPCs (migration 112).
  - Custom base URLs (LICENSED_INTEGRATOR) are strictly validated (HTTPS only,
    blocking localhost, loopback, private RFC1918, link-local, and metadata IPs).
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import socket
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import structlog

from app.database import call_rpc, fetch_many, fetch_one, insert_one, update_one

log = structlog.get_logger(__name__)

VALID_PROVIDERS = ("FBR_PRAL_DI", "FBR_TIER1_POS", "LICENSED_INTEGRATOR")
VALID_ENVIRONMENTS = ("SANDBOX", "PRODUCTION")
VALID_PROVINCES = (
    "Punjab",
    "Sindh",
    "Khyber Pakhtunkhwa",
    "Balochistan",
    "Islamabad Capital Territory",
    "Gilgit-Baltistan",
    "Azad Jammu and Kashmir",
)

# Official FBR / PRAL Digital Invoicing defaults (v1.12).
FBR_DEFAULT_ENDPOINTS: Dict[Tuple[str, str], Dict[str, str]] = {
    ("FBR_PRAL_DI", "SANDBOX"): {
        "post": "https://gw.fbr.gov.pk/di_data/v1/di/postinvoicedata_sb",
        "validate": "https://gw.fbr.gov.pk/di_data/v1/di/validateinvoicedata_sb",
        "probe": "https://gw.fbr.gov.pk/pdi/v1/provinces",
    },
    ("FBR_PRAL_DI", "PRODUCTION"): {
        "post": "https://gw.fbr.gov.pk/di_data/v1/di/postinvoicedata",
        "validate": "https://gw.fbr.gov.pk/di_data/v1/di/validateinvoicedata",
        "probe": "https://gw.fbr.gov.pk/pdi/v1/provinces",
    },
    ("FBR_TIER1_POS", "SANDBOX"): {
        "post": "https://esp.fbr.gov.pk:8244/FBR/v1/api/Live/PostData",
        "validate": "https://esp.fbr.gov.pk:8244/FBR/v1/api/Live/PostData",
        "probe": "https://gw.fbr.gov.pk/pdi/v1/provinces",
    },
    ("FBR_TIER1_POS", "PRODUCTION"): {
        "post": "https://gw.fbr.gov.pk/imsp/v1/api/Live/PostData",
        "validate": "https://gw.fbr.gov.pk/imsp/v1/api/Live/PostData",
        "probe": "https://gw.fbr.gov.pk/pdi/v1/provinces",
    },
}

MAX_SECRET_BYTES = 65_536  # 64 KB cap for PEM/PFX certificate payloads


def validate_https_base_url(raw_url: str) -> str:
    """Validate a custom Licensed Integrator HTTPS URL against SSRF."""
    url = (raw_url or "").strip().rstrip("/")
    if not url:
        raise ValueError("api_base_url is required for LICENSED_INTEGRATOR.")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise ValueError("api_base_url must use https://.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("api_base_url must include a valid hostname.")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("api_base_url cannot point to a local or internal hostname.")

    # Block direct IP literals in private/loopback/link-local/reserved ranges.
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError("api_base_url cannot point to a private, loopback, or reserved IP address.")
    else:
        # Best-effort DNS resolution guard (skipped cleanly if offline/unit test).
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
            for info in infos:
                resolved = ipaddress.ip_address(info[4][0])
                if (
                    resolved.is_private
                    or resolved.is_loopback
                    or resolved.is_link_local
                    or resolved.is_multicast
                    or resolved.is_reserved
                    or resolved.is_unspecified
                ):
                    raise ValueError("api_base_url resolves to a disallowed internal IP address.")
        except socket.gaierror:
            pass

    return url


def _mask_token_last4(token: str) -> str:
    cleaned = token.strip()
    return cleaned[-4:] if len(cleaned) >= 4 else cleaned


def _compute_cert_metadata(cert_content: str, filename: Optional[str] = None) -> Dict[str, Any]:
    """Compute SHA-256 fingerprint & optional X.509 expiry without leaking cert body."""
    raw = cert_content.encode("utf-8")
    if len(raw) > MAX_SECRET_BYTES:
        raise ValueError("Certificate exceeds the 64 KB size limit.")
    digest = hashlib.sha256(raw).hexdigest()
    fingerprint = ":".join(digest[i : i + 2].upper() for i in range(0, 32, 2))
    expires_at: Optional[str] = None

    # Best-effort PEM X.509 expiry extraction when cryptography is available.
    if "BEGIN CERTIFICATE" in cert_content:
        try:
            from cryptography import x509  # type: ignore

            cert_obj = x509.load_pem_x509_certificate(raw)
            exp = getattr(cert_obj, "not_valid_after_utc", None) or cert_obj.not_valid_after
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            expires_at = exp.isoformat()
        except Exception:
            pass

    safe_filename = None
    if filename:
        safe_filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename.strip())[:120]

    return {
        "cert_fingerprint": fingerprint,
        "cert_expires_at": expires_at,
        "cert_filename": safe_filename,
    }


def _resolve_endpoints(conn: Dict[str, Any]) -> Dict[str, str]:
    provider = str(conn.get("provider") or "FBR_PRAL_DI").upper()
    env = str(conn.get("environment") or "SANDBOX").upper()
    if provider == "LICENSED_INTEGRATOR":
        base = validate_https_base_url(str(conn.get("api_base_url") or ""))
        return {
            "post": f"{base}/invoices",
            "validate": f"{base}/invoices/validate",
            "probe": f"{base}/health",
        }
    return FBR_DEFAULT_ENDPOINTS.get(
        (provider, env),
        FBR_DEFAULT_ENDPOINTS[("FBR_PRAL_DI", "SANDBOX")],
    )


def sanitize_connection_view(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return a browser-safe representation of the org's e-invoicing link state."""
    if not row:
        return {
            "configured": False,
            "provider": "FBR_PRAL_DI",
            "environment": "SANDBOX",
            "status": "NOT_CONFIGURED",
            "api_base_url": None,
            "seller_ntn_cnic": "",
            "seller_strn": None,
            "seller_business_name": "",
            "seller_province": "",
            "seller_address": "",
            "pos_id": None,
            "default_scenario_id": "SN001",
            "has_token": False,
            "token_last4": None,
            "has_certificate": False,
            "has_private_key": False,
            "cert_filename": None,
            "cert_fingerprint": None,
            "cert_expires_at": None,
            "auto_submit": False,
            "last_verified_at": None,
            "last_error": None,
            "updated_at": None,
        }
    return {
        "configured": row.get("status") not in (None, "NOT_CONFIGURED", "REVOKED"),
        "id": str(row["id"]) if row.get("id") else None,
        "provider": row.get("provider") or "FBR_PRAL_DI",
        "environment": row.get("environment") or "SANDBOX",
        "status": row.get("status") or "NOT_CONFIGURED",
        "api_base_url": row.get("api_base_url"),
        "seller_ntn_cnic": row.get("seller_ntn_cnic") or "",
        "seller_strn": row.get("seller_strn"),
        "seller_business_name": row.get("seller_business_name") or "",
        "seller_province": row.get("seller_province") or "",
        "seller_address": row.get("seller_address") or "",
        "pos_id": row.get("pos_id"),
        "default_scenario_id": row.get("default_scenario_id") or "SN001",
        "has_token": bool(row.get("token_vault_secret_id") or row.get("token_last4")),
        "token_last4": row.get("token_last4"),
        "has_certificate": bool(row.get("cert_vault_secret_id") or row.get("cert_fingerprint")),
        "has_private_key": bool(row.get("cert_key_vault_secret_id")),
        "cert_filename": row.get("cert_filename"),
        "cert_fingerprint": row.get("cert_fingerprint"),
        "cert_expires_at": row.get("cert_expires_at"),
        "auto_submit": bool(row.get("auto_submit", False)),
        "last_verified_at": row.get("last_verified_at"),
        "last_error": row.get("last_error"),
        "updated_at": row.get("updated_at"),
    }


async def _upsert_secret(organization_id: uuid.UUID, kind: str, value: str) -> Optional[str]:
    result = await call_rpc(
        "upsert_org_einvoicing_secret",
        params={
            "p_organization_id": str(organization_id),
            "p_kind": kind,
            "p_secret_value": value,
        },
    )
    if isinstance(result, list) and result:
        return str(result[0])
    if result:
        return str(result)
    return None


async def _get_secret(organization_id: uuid.UUID, kind: str) -> Optional[str]:
    result = await call_rpc(
        "get_org_einvoicing_secret",
        params={"p_organization_id": str(organization_id), "p_kind": kind},
    )
    if isinstance(result, list):
        return str(result[0]) if result and result[0] else None
    return str(result) if result else None


async def _delete_secret(organization_id: uuid.UUID, kind: str) -> None:
    await call_rpc(
        "delete_org_einvoicing_secret",
        params={"p_organization_id": str(organization_id), "p_kind": kind},
    )


async def get_einvoicing_status(organization_id: uuid.UUID) -> Dict[str, Any]:
    row = await fetch_one(
        "org_einvoicing_connections",
        filters={"organization_id": str(organization_id)},
    )
    return sanitize_connection_view(row)


async def _probe_provider_handshake(
    conn: Dict[str, Any],
    *,
    bearer_token: str,
) -> Tuple[bool, Optional[str]]:
    """Run an honest read-only handshake against the configured provider."""
    endpoints = _resolve_endpoints(conn)
    probe_url = endpoints["probe"]
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            resp = await client.get(probe_url, headers=headers)
    except httpx.TimeoutException:
        return False, "Provider handshake timed out while verifying credentials."
    except httpx.RequestError as exc:
        return False, f"Could not reach provider endpoint ({type(exc).__name__})."

    if resp.status_code in (200, 204):
        return True, None
    if resp.status_code in (401, 403):
        return False, f"Provider rejected credentials (HTTP {resp.status_code}). Check your Bearer token or API key."
    return False, f"Provider verification returned HTTP {resp.status_code}."


async def connect_einvoicing(
    organization_id: uuid.UUID,
    *,
    payload: Dict[str, Any],
    user_id: Optional[uuid.UUID] = None,
    verify_now: bool = True,
) -> Dict[str, Any]:
    """Save org fiscal profile + Vault-encrypted credentials, then verify live."""
    provider = str(payload.get("provider") or "FBR_PRAL_DI").strip().upper()
    if provider not in VALID_PROVIDERS:
        raise ValueError(f"Unsupported provider. Choose one of: {', '.join(VALID_PROVIDERS)}.")

    environment = str(payload.get("environment") or "SANDBOX").strip().upper()
    if environment not in VALID_ENVIRONMENTS:
        raise ValueError("Environment must be SANDBOX or PRODUCTION.")

    seller_ntn_cnic = str(payload.get("seller_ntn_cnic") or "").strip()
    seller_business_name = str(payload.get("seller_business_name") or "").strip()
    seller_province = str(payload.get("seller_province") or "").strip()
    seller_address = str(payload.get("seller_address") or "").strip()
    seller_strn = str(payload.get("seller_strn") or "").strip() or None
    pos_id = str(payload.get("pos_id") or "").strip() or None
    default_scenario_id = str(payload.get("default_scenario_id") or "SN001").strip() or "SN001"
    auto_submit = bool(payload.get("auto_submit", False))

    if not seller_ntn_cnic:
        raise ValueError("seller_ntn_cnic is required.")
    if not seller_business_name:
        raise ValueError("seller_business_name is required.")
    if not seller_province:
        raise ValueError("seller_province is required.")
    if not seller_address:
        raise ValueError("seller_address is required.")
    if provider == "FBR_TIER1_POS" and not pos_id:
        raise ValueError("pos_id is required for FBR_TIER1_POS.")

    api_base_url: Optional[str] = None
    if provider == "LICENSED_INTEGRATOR":
        api_base_url = validate_https_base_url(str(payload.get("api_base_url") or ""))

    existing = await fetch_one(
        "org_einvoicing_connections",
        filters={"organization_id": str(organization_id)},
    )

    raw_token = str(payload.get("bearer_token") or payload.get("api_key") or "").strip()
    raw_cert = str(payload.get("certificate_pem") or "").strip()
    raw_cert_b64 = str(payload.get("certificate_base64") or "").strip()
    raw_key = str(payload.get("private_key_pem") or "").strip()
    cert_filename = payload.get("cert_filename")

    if raw_cert_b64 and not raw_cert:
        try:
            decoded = base64.b64decode(raw_cert_b64, validate=True)
            if len(decoded) > MAX_SECRET_BYTES:
                raise ValueError("Certificate exceeds the 64 KB size limit.")
            # Preserve ASCII PEM directly when valid, otherwise keep base64 payload for PFX.
            try:
                text = decoded.decode("utf-8")
                raw_cert = text if "BEGIN" in text else raw_cert_b64
            except UnicodeDecodeError:
                raw_cert = raw_cert_b64
        except Exception as exc:
            if "64 KB" in str(exc):
                raise
            raise ValueError("Invalid base64 certificate upload.")

    has_existing_token = bool(existing and existing.get("token_vault_secret_id"))
    if not raw_token and not has_existing_token:
        raise ValueError("A Bearer security token or API key is required for initial onboarding.")

    now_iso = datetime.now(timezone.utc).isoformat()
    fields: Dict[str, Any] = {
        "organization_id": str(organization_id),
        "provider": provider,
        "environment": environment,
        "api_base_url": api_base_url,
        "seller_ntn_cnic": seller_ntn_cnic,
        "seller_strn": seller_strn,
        "seller_business_name": seller_business_name,
        "seller_province": seller_province,
        "seller_address": seller_address,
        "pos_id": pos_id,
        "default_scenario_id": default_scenario_id,
        "auto_submit": auto_submit,
        "updated_by": str(user_id) if user_id else None,
        "updated_at": now_iso,
        "status": "PENDING_VERIFICATION",
        "last_error": None,
    }

    if raw_token:
        token_secret_id = await _upsert_secret(organization_id, "token", raw_token)
        fields["token_vault_secret_id"] = token_secret_id
        fields["token_last4"] = _mask_token_last4(raw_token)

    if raw_cert:
        cert_meta = _compute_cert_metadata(raw_cert, filename=cert_filename)
        cert_secret_id = await _upsert_secret(organization_id, "cert", raw_cert)
        fields["cert_vault_secret_id"] = cert_secret_id
        fields["cert_fingerprint"] = cert_meta["cert_fingerprint"]
        fields["cert_expires_at"] = cert_meta["cert_expires_at"]
        fields["cert_filename"] = cert_meta["cert_filename"]

    if raw_key:
        if len(raw_key.encode("utf-8")) > MAX_SECRET_BYTES:
            raise ValueError("Private key exceeds the 64 KB size limit.")
        key_secret_id = await _upsert_secret(organization_id, "cert_key", raw_key)
        fields["cert_key_vault_secret_id"] = key_secret_id

    if existing and existing.get("id"):
        saved = await update_one(
            "org_einvoicing_connections",
            row_id=uuid.UUID(str(existing["id"])),
            organization_id=organization_id,
            data=fields,
        )
    else:
        saved = await insert_one("org_einvoicing_connections", data=fields)

    if verify_now:
        token_for_probe = raw_token or await _get_secret(organization_id, "token") or ""
        ok, err_msg = await _probe_provider_handshake(saved, bearer_token=token_for_probe)
        verify_updates: Dict[str, Any] = {
            "status": "LINKED" if ok else "ERROR",
            "last_error": None if ok else err_msg,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if ok:
            verify_updates["last_verified_at"] = datetime.now(timezone.utc).isoformat()
        saved = await update_one(
            "org_einvoicing_connections",
            row_id=uuid.UUID(str(saved["id"])),
            organization_id=organization_id,
            data=verify_updates,
        )

    return sanitize_connection_view(saved)


async def test_einvoicing_connection(organization_id: uuid.UUID) -> Dict[str, Any]:
    """Re-verify the organization's linked Vault credentials."""
    conn = await fetch_one(
        "org_einvoicing_connections",
        filters={"organization_id": str(organization_id)},
    )
    if not conn or conn.get("status") in (None, "NOT_CONFIGURED", "REVOKED"):
        raise ValueError("E-invoicing is not configured for this organization yet.")

    token = await _get_secret(organization_id, "token")
    if not token:
        raise ValueError("Stored e-invoicing token is missing from Vault. Please re-enter credentials.")

    ok, err_msg = await _probe_provider_handshake(conn, bearer_token=token)
    updates: Dict[str, Any] = {
        "status": "LINKED" if ok else "ERROR",
        "last_error": None if ok else err_msg,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if ok:
        updates["last_verified_at"] = datetime.now(timezone.utc).isoformat()

    updated = await update_one(
        "org_einvoicing_connections",
        row_id=uuid.UUID(str(conn["id"])),
        organization_id=organization_id,
        data=updates,
    )
    return {
        "ok": ok,
        "error": err_msg,
        "connection": sanitize_connection_view(updated),
    }


async def disconnect_einvoicing(
    organization_id: uuid.UUID,
    *,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Revoke connection and remove all encrypted credentials from Supabase Vault."""
    for kind in ("token", "cert", "cert_key"):
        try:
            await _delete_secret(organization_id, kind)
        except Exception as exc:
            log.warning("einvoicing.delete_secret_failed", kind=kind, error=str(exc)[:120])

    existing = await fetch_one(
        "org_einvoicing_connections",
        filters={"organization_id": str(organization_id)},
    )
    if not existing:
        return sanitize_connection_view(None)

    updated = await update_one(
        "org_einvoicing_connections",
        row_id=uuid.UUID(str(existing["id"])),
        organization_id=organization_id,
        data={
            "status": "REVOKED",
            "token_vault_secret_id": None,
            "token_last4": None,
            "cert_vault_secret_id": None,
            "cert_key_vault_secret_id": None,
            "cert_filename": None,
            "cert_fingerprint": None,
            "cert_expires_at": None,
            "auto_submit": False,
            "last_error": None,
            "updated_by": str(user_id) if user_id else None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return sanitize_connection_view(updated)


def build_fbr_invoice_payload(
    *,
    conn: Dict[str, Any],
    invoice: Dict[str, Any],
    items: List[Dict[str, Any]],
    customer: Dict[str, Any],
    products_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Map an ERP sales invoice into the FBR Digital Invoicing v1.12 JSON payload."""
    prods = products_by_id or {}
    buyer_ntn = str(customer.get("ntn") or customer.get("tax_number") or "").strip()
    buyer_strn = str(customer.get("strn") or "").strip()
    is_registered = bool(buyer_ntn or buyer_strn or str(customer.get("gst_status") or "").upper() == "REGISTERED")

    fbr_items: List[Dict[str, Any]] = []
    for line in items:
        pid = str(line.get("product_id") or "")
        prod = prods.get(pid, {}) if pid else {}
        qty = float(line.get("quantity") or 1.0)
        unit_price = float(line.get("unit_price") or 0.0)
        discount = float(line.get("discount_amount") or 0.0)
        tax_amt = float(line.get("tax_amount") or 0.0)
        excl_value = round(max(0.0, (qty * unit_price) - discount), 2)
        total_val = round(excl_value + tax_amt, 2)
        rate_pct = round((tax_amt / excl_value) * 100.0, 2) if excl_value > 0 and tax_amt > 0 else 0.0
        rate_str = f"{int(rate_pct)}%" if rate_pct.is_integer() else f"{rate_pct}%"

        fbr_items.append({
            "hsCode": str(prod.get("hs_code") or line.get("hs_code") or "").strip(),
            "productDescription": str(line.get("description") or prod.get("name") or "Item").strip()[:200],
            "rate": rate_str,
            "uoM": str(prod.get("fbr_uom") or "Numbers, pieces, units").strip(),
            "quantity": qty,
            "totalValues": total_val,
            "valueSalesExcludingST": excl_value,
            "fixedNotifiedValueOrRetailPrice": 0.0,
            "salesTaxApplicable": round(tax_amt, 2),
            "salesTaxWithheldAtSource": 0.0,
            "extraTax": 0.0,
            "furtherTax": 0.0,
            "sroScheduleNo": str(prod.get("sro_schedule_no") or "").strip(),
            "fedPayable": 0.0,
            "discount": round(discount, 2),
            "saleType": str(prod.get("default_sale_type") or "Goods at standard rate (default)").strip(),
            "sroItemSerialNo": str(prod.get("sro_item_serial_no") or "").strip(),
        })

    payload: Dict[str, Any] = {
        "invoiceType": "Sale Invoice",
        "invoiceDate": str(invoice.get("invoice_date") or "")[:10],
        "sellerBusinessName": str(conn.get("seller_business_name") or "").strip(),
        "sellerProvince": str(conn.get("seller_province") or "").strip(),
        "sellerNTNCNIC": str(conn.get("seller_ntn_cnic") or "").strip(),
        "sellerAddress": str(conn.get("seller_address") or "").strip(),
        "buyerNTNCNIC": buyer_ntn,
        "buyerBusinessName": str(customer.get("name") or "Walk-in Customer").strip(),
        "buyerProvince": str(customer.get("province") or conn.get("seller_province") or "").strip(),
        "buyerAddress": str(customer.get("address") or "N/A").strip(),
        "buyerRegistrationType": "Registered" if is_registered else "Unregistered",
        "invoiceRefNo": str(invoice.get("invoice_number") or ""),
        "items": fbr_items,
    }
    if str(conn.get("environment") or "SANDBOX").upper() == "SANDBOX":
        payload["scenarioId"] = str(conn.get("default_scenario_id") or "SN001").strip()
    return payload


def parse_fbr_response(body: Any) -> Dict[str, Any]:
    """Parse FBR/PRAL response status codes (00 valid / 01 invalid + item errors)."""
    if not isinstance(body, dict):
        return {
            "ok": False,
            "status_code": None,
            "fbr_invoice_number": None,
            "qr_payload": None,
            "error": "Unexpected non-JSON response from e-invoicing provider.",
        }

    vr = body.get("validationResponse") if isinstance(body.get("validationResponse"), dict) else body
    status_code = str(vr.get("statusCode") or body.get("statusCode") or "").strip() or None
    inv_no = (
        str(body.get("invoiceNumber") or body.get("fbrInvoiceNumber") or vr.get("invoiceNumber") or "").strip()
        or None
    )
    qr = str(body.get("qrCode") or body.get("qr_payload") or inv_no or "").strip() or None

    item_errors: List[str] = []
    statuses = vr.get("invoiceStatuses") if isinstance(vr.get("invoiceStatuses"), list) else []
    for st in statuses:
        if isinstance(st, dict) and str(st.get("statusCode") or "") != "00":
            code = st.get("errorCode") or st.get("statusCode") or "ERR"
            msg = st.get("error") or st.get("errorMessage") or "Invalid line item"
            item_errors.append(f"Line {st.get('itemSNo', '?')} ({code}): {msg}")

    if status_code == "00" and not item_errors:
        return {
            "ok": True,
            "status_code": status_code,
            "fbr_invoice_number": inv_no,
            "qr_payload": qr,
            "error": None,
        }

    top_err = vr.get("error") or body.get("error") or body.get("message") or ""
    combined = "; ".join([e for e in ([str(top_err).strip()] + item_errors) if e]) or (
        f"Provider returned status code {status_code or 'unknown'}."
    )
    return {
        "ok": False,
        "status_code": status_code,
        "fbr_invoice_number": inv_no,
        "qr_payload": None,
        "error": combined,
    }


async def submit_invoice_to_fbr(
    organization_id: uuid.UUID,
    *,
    invoice_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Submit a finalized ERP sales invoice to the org's linked e-invoicing provider."""
    conn = await fetch_one(
        "org_einvoicing_connections",
        filters={"organization_id": str(organization_id)},
    )
    if not conn or conn.get("status") != "LINKED":
        raise ValueError("Organization is not linked for e-invoicing. Configure and verify credentials in Settings first.")

    invoice = await fetch_one(
        "invoices",
        filters={"id": str(invoice_id), "organization_id": str(organization_id)},
    )
    if not invoice:
        raise ValueError("Invoice not found.")
    if str(invoice.get("status") or "").upper() in ("DRAFT", "VOID"):
        raise ValueError("Only finalized (non-draft, non-void) invoices can be submitted for e-invoicing.")
    if str(invoice.get("fbr_status") or "").upper() == "SUBMITTED" and invoice.get("fbr_invoice_number"):
        return {
            "already_submitted": True,
            "fbr_status": "SUBMITTED",
            "fbr_invoice_number": invoice.get("fbr_invoice_number"),
            "fbr_qr_payload": invoice.get("fbr_qr_payload"),
        }

    token = await _get_secret(organization_id, "token")
    if not token:
        raise ValueError("Stored e-invoicing token not found in Vault.")

    items = await fetch_many(
        "invoice_items",
        filters={"invoice_id": str(invoice_id), "organization_id": str(organization_id)},
        limit=500,
    )
    customer = await fetch_one(
        "customers",
        filters={"id": str(invoice["customer_id"]), "organization_id": str(organization_id)},
    ) or {}

    product_ids = [str(it["product_id"]) for it in (items or []) if it.get("product_id")]
    products_by_id: Dict[str, Dict[str, Any]] = {}
    if product_ids:
        all_prods = await fetch_many(
            "products",
            filters={"organization_id": str(organization_id)},
            limit=1000,
        )
        products_by_id = {str(p["id"]): p for p in (all_prods or []) if str(p.get("id")) in product_ids}

    req_payload = build_fbr_invoice_payload(
        conn=conn,
        invoice=invoice,
        items=items or [],
        customer=customer,
        products_by_id=products_by_id,
    )
    post_url = _resolve_endpoints(conn)["post"]

    http_status: Optional[int] = None
    resp_body: Any = None
    parsed: Dict[str, Any]
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            resp = await client.post(
                post_url,
                json=req_payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            http_status = resp.status_code
            try:
                resp_body = resp.json()
            except Exception:
                resp_body = {"raw": resp.text[:1000]}
            parsed = parse_fbr_response(resp_body)
            if resp.status_code >= 400 and parsed["ok"]:
                parsed["ok"] = False
                parsed["error"] = f"Provider HTTP {resp.status_code}"
    except httpx.TimeoutException:
        parsed = {"ok": False, "status_code": None, "fbr_invoice_number": None, "qr_payload": None, "error": "E-invoicing provider timed out."}
    except httpx.RequestError as exc:
        parsed = {"ok": False, "status_code": None, "fbr_invoice_number": None, "qr_payload": None, "error": f"Network error ({type(exc).__name__})."}

    now_iso = datetime.now(timezone.utc).isoformat()
    sub_row = await insert_one(
        "einvoicing_submissions",
        data={
            "organization_id": str(organization_id),
            "invoice_id": str(invoice_id),
            "provider": conn["provider"],
            "environment": conn["environment"],
            "status": "SUBMITTED" if parsed["ok"] else "FAILED",
            "http_status": http_status,
            "fbr_status_code": parsed.get("status_code"),
            "fbr_invoice_number": parsed.get("fbr_invoice_number"),
            "qr_payload": parsed.get("qr_payload"),
            "request_payload": req_payload,
            "response_payload": resp_body if isinstance(resp_body, dict) else {"raw": str(resp_body)[:1000]},
            "error_message": parsed.get("error"),
            "submitted_by": str(user_id) if user_id else None,
        },
    )

    inv_updates: Dict[str, Any] = {
        "fbr_status": "SUBMITTED" if parsed["ok"] else "FAILED",
        "fbr_last_error": None if parsed["ok"] else parsed.get("error"),
        "updated_at": now_iso,
    }
    if parsed["ok"]:
        inv_updates["fbr_invoice_number"] = parsed.get("fbr_invoice_number")
        inv_updates["fbr_qr_payload"] = parsed.get("qr_payload")
        inv_updates["fbr_submitted_at"] = now_iso

    await update_one(
        "invoices",
        row_id=invoice_id,
        organization_id=organization_id,
        data=inv_updates,
    )

    return {
        "ok": parsed["ok"],
        "fbr_status": inv_updates["fbr_status"],
        "fbr_invoice_number": parsed.get("fbr_invoice_number"),
        "fbr_qr_payload": parsed.get("qr_payload"),
        "error": parsed.get("error"),
        "submission_id": str(sub_row.get("id")) if sub_row.get("id") else None,
    }
