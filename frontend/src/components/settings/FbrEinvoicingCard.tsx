"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, Link2, RefreshCw, ShieldCheck, Trash2, Upload } from "lucide-react";
import {
  connectEinvoicing,
  disconnectEinvoicing,
  getEinvoicingStatus,
  testEinvoicingConnection,
  type EinvoicingConnection,
  type EinvoicingEnvironment,
  type EinvoicingProvider,
} from "@/lib/api/client";
import type { OrgContext } from "@/lib/hooks/useOrg";
import { cn } from "@/lib/utils/cn";

const inputCls =
  "w-full px-3 py-2 rounded-xl bg-bg-primary border border-border-default text-sm text-text-primary placeholder:text-text-muted focus:outline-none focus:ring-2 focus:ring-ai-100 focus:border-ai-300 transition-colors";

const PROVINCES = [
  "Punjab",
  "Sindh",
  "Khyber Pakhtunkhwa",
  "Balochistan",
  "Islamabad Capital Territory",
  "Gilgit-Baltistan",
  "Azad Jammu and Kashmir",
];

const PROVIDERS: { id: EinvoicingProvider; label: string; hint: string }[] = [
  {
    id: "FBR_PRAL_DI",
    label: "FBR / PRAL Digital Invoicing",
    hint: "Direct FBR IRIS bearer token and optional client certificate",
  },
  {
    id: "LICENSED_INTEGRATOR",
    label: "Licensed Integrator (Custom HTTPS API)",
    hint: "Connect any PRAL-approved intermediary using its base URL and API key",
  },
  {
    id: "FBR_TIER1_POS",
    label: "FBR Tier-1 POS",
    hint: "Retail POS fiscalization profile with assigned POS ID",
  },
];

const MAX_CERT_BYTES = 65_536;

function StatusPill({ status, environment }: { status: EinvoicingConnection["status"]; environment: EinvoicingEnvironment }) {
  const styles: Record<EinvoicingConnection["status"], string> = {
    LINKED: "bg-success-50 text-success-700 border-success-200",
    PENDING_VERIFICATION: "bg-warning-50 text-warning-700 border-warning-200",
    ERROR: "bg-error-50 text-error-700 border-error-200",
    REVOKED: "bg-bg-primary text-text-secondary border-border-default",
    NOT_CONFIGURED: "bg-bg-primary text-text-secondary border-border-default",
  };
  const label =
    status === "LINKED"
      ? `Linked (${environment === "PRODUCTION" ? "Production" : "Sandbox"})`
      : status === "PENDING_VERIFICATION"
      ? "Pending Verification"
      : status === "ERROR"
      ? "Verification Failed"
      : status === "REVOKED"
      ? "Disconnected"
      : "Not Connected";
  return (
    <span className={cn("inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs font-medium", styles[status])}>
      <span
        className={cn(
          "w-1.5 h-1.5 rounded-full",
          status === "LINKED"
            ? "bg-success-600"
            : status === "ERROR"
            ? "bg-error-600"
            : status === "PENDING_VERIFICATION"
            ? "bg-warning-600"
            : "bg-text-muted"
        )}
      />
      {label}
    </span>
  );
}

export default function FbrEinvoicingCard({
  org,
  canManage,
}: {
  org: OrgContext;
  canManage: boolean;
}) {
  const [conn, setConn] = useState<EinvoicingConnection | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [provider, setProvider] = useState<EinvoicingProvider>("FBR_PRAL_DI");
  const [environment, setEnvironment] = useState<EinvoicingEnvironment>("SANDBOX");
  const [apiBaseUrl, setApiBaseUrl] = useState("");
  const [sellerNtnCnic, setSellerNtnCnic] = useState(org.tax_number ?? "");
  const [sellerStrn, setSellerStrn] = useState("");
  const [sellerBusinessName, setSellerBusinessName] = useState(org.legal_name || org.name || "");
  const [sellerProvince, setSellerProvince] = useState("Punjab");
  const [sellerAddress, setSellerAddress] = useState("");
  const [posId, setPosId] = useState("");
  const [scenarioId, setScenarioId] = useState("SN001");
  const [bearerToken, setBearerToken] = useState("");
  const [certBase64, setCertBase64] = useState<string | null>(null);
  const [certFilename, setCertFilename] = useState<string | null>(null);
  const [privateKeyPem, setPrivateKeyPem] = useState("");
  const [autoSubmit, setAutoSubmit] = useState(false);

  const applyConnection = useCallback(
    (c: EinvoicingConnection) => {
      setConn(c);
      setProvider(c.provider);
      setEnvironment(c.environment);
      setApiBaseUrl(c.api_base_url ?? "");
      setSellerNtnCnic(c.seller_ntn_cnic || org.tax_number || "");
      setSellerStrn(c.seller_strn ?? "");
      setSellerBusinessName(c.seller_business_name || org.legal_name || org.name || "");
      setSellerProvince(c.seller_province || "Punjab");
      setSellerAddress(c.seller_address ?? "");
      setPosId(c.pos_id ?? "");
      setScenarioId(c.default_scenario_id || "SN001");
      setAutoSubmit(Boolean(c.auto_submit));
    },
    [org.legal_name, org.name, org.tax_number]
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getEinvoicingStatus();
      applyConnection(res.connection);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load e-invoicing status.");
    } finally {
      setLoading(false);
    }
  }, [applyConnection]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCertFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > MAX_CERT_BYTES) {
      setError("Certificate file must be 64 KB or smaller.");
      return;
    }
    setError(null);
    const buf = await file.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let binary = "";
    for (let i = 0; i < bytes.length; i += 1) {
      binary += String.fromCharCode(bytes[i]);
    }
    setCertBase64(btoa(binary));
    setCertFilename(file.name);
  };

  const handleConnect = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await connectEinvoicing({
        provider,
        environment,
        api_base_url: provider === "LICENSED_INTEGRATOR" ? apiBaseUrl.trim() : undefined,
        seller_ntn_cnic: sellerNtnCnic.trim(),
        seller_strn: sellerStrn.trim() || undefined,
        seller_business_name: sellerBusinessName.trim(),
        seller_province: sellerProvince,
        seller_address: sellerAddress.trim(),
        pos_id: provider === "FBR_TIER1_POS" ? posId.trim() : undefined,
        default_scenario_id: scenarioId.trim() || "SN001",
        bearer_token: bearerToken.trim() || undefined,
        certificate_base64: certBase64 ?? undefined,
        cert_filename: certFilename ?? undefined,
        private_key_pem: privateKeyPem.trim() || undefined,
        auto_submit: autoSubmit,
        verify_now: true,
      });
      applyConnection(res.connection);
      // Immediately clear raw credential inputs from browser state after Vault save.
      setBearerToken("");
      setCertBase64(null);
      setCertFilename(null);
      setPrivateKeyPem("");
      if (res.connection.status === "LINKED") {
        setNotice("Organization credentials encrypted in Vault and verified successfully.");
      } else {
        setError(res.connection.last_error || "Credentials saved, but live verification failed.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not link organization.");
    } finally {
      setBusy(false);
    }
  };

  const handleRetest = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await testEinvoicingConnection();
      applyConnection(res.connection);
      if (res.ok) {
        setNotice("Connection verified successfully.");
      } else {
        setError(res.error || "Verification failed.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not verify connection.");
    } finally {
      setBusy(false);
    }
  };

  const handleDisconnect = async () => {
    if (!window.confirm("Disconnect e-invoicing and permanently wipe stored credentials from Vault?")) {
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await disconnectEinvoicing();
      applyConnection(res.connection);
      setBearerToken("");
      setCertBase64(null);
      setCertFilename(null);
      setPrivateKeyPem("");
      setNotice("Disconnected and removed all encrypted credentials from Vault.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not disconnect e-invoicing.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="bg-bg-surface rounded-2xl border border-border-subtle p-5 sm:p-6 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-ai-600" />
            <h2 className="text-sm font-semibold text-text-primary">
              FBR E-Invoicing Onboarding
            </h2>
          </div>
          <p className="text-xs text-text-secondary mt-0.5">
            Link your organization once with FBR/PRAL or a licensed integrator. Tokens and certificates are encrypted in Vault and never returned to the browser.
          </p>
        </div>
        {conn && <StatusPill status={conn.status} environment={conn.environment} />}
      </div>

      {loading ? (
        <p className="text-xs text-text-muted">Loading e-invoicing configuration...</p>
      ) : (
        <>
          {conn?.configured && (
            <div className="rounded-xl bg-bg-primary border border-border-subtle p-3.5 text-xs space-y-1">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-text-secondary">
                <span>
                  <strong className="text-text-primary">Token:</strong>{" "}
                  {conn.has_token ? `Stored in Vault (•••• ${conn.token_last4 ?? "****"})` : "Not set"}
                </span>
                {conn.has_certificate && (
                  <span>
                    <strong className="text-text-primary">Certificate:</strong>{" "}
                    {conn.cert_filename || "Uploaded"} ({conn.cert_fingerprint?.slice(0, 17)}...)
                  </span>
                )}
                {conn.last_verified_at && (
                  <span>
                    <strong className="text-text-primary">Last verified:</strong>{" "}
                    {new Date(conn.last_verified_at).toLocaleString()}
                  </span>
                )}
              </div>
              {conn.cert_expires_at && (
                <p className="text-text-muted">
                  Certificate expires: {new Date(conn.cert_expires_at).toLocaleDateString()}
                </p>
              )}
              {conn.last_error && (
                <p className="text-error-600 pt-1">{conn.last_error}</p>
              )}
            </div>
          )}

          {/* Provider selector */}
          <div className="grid sm:grid-cols-3 gap-2.5">
            {PROVIDERS.map((p) => (
              <button
                key={p.id}
                type="button"
                disabled={!canManage || busy}
                onClick={() => setProvider(p.id)}
                className={cn(
                  "text-left rounded-xl border p-3 transition-colors disabled:opacity-60",
                  provider === p.id
                    ? "border-ai-300 bg-ai-50/60 ring-2 ring-ai-100"
                    : "border-border-subtle hover:border-ai-200"
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-text-primary">{p.label}</span>
                  {provider === p.id && <Check className="w-3.5 h-3.5 text-ai-600 shrink-0" />}
                </div>
                <p className="text-[11px] text-text-secondary mt-1">{p.hint}</p>
              </button>
            ))}
          </div>

          <div className="grid sm:grid-cols-2 gap-3">
            <div>
              <label className="text-xs font-medium text-text-secondary">Environment</label>
              <select
                className={`${inputCls} mt-1`}
                value={environment}
                disabled={!canManage || busy}
                onChange={(e) => setEnvironment(e.target.value as EinvoicingEnvironment)}
              >
                <option value="SANDBOX">Sandbox (recommended for initial testing)</option>
                <option value="PRODUCTION">Production (live FBR reporting)</option>
              </select>
            </div>
            <div>
              <label className="text-xs font-medium text-text-secondary">Province</label>
              <select
                className={`${inputCls} mt-1`}
                value={sellerProvince}
                disabled={!canManage || busy}
                onChange={(e) => setSellerProvince(e.target.value)}
              >
                {PROVINCES.map((pv) => (
                  <option key={pv} value={pv}>{pv}</option>
                ))}
              </select>
            </div>

            {provider === "LICENSED_INTEGRATOR" && (
              <div className="sm:col-span-2">
                <label className="text-xs font-medium text-text-secondary">
                  Integrator HTTPS Base URL
                </label>
                <input
                  className={`${inputCls} mt-1`}
                  placeholder="https://api.your-integrator.pk/v1"
                  value={apiBaseUrl}
                  disabled={!canManage || busy}
                  onChange={(e) => setApiBaseUrl(e.target.value)}
                />
              </div>
            )}

            <div>
              <label className="text-xs font-medium text-text-secondary">Seller NTN / CNIC</label>
              <input
                className={`${inputCls} mt-1`}
                placeholder="1234567-8"
                value={sellerNtnCnic}
                disabled={!canManage || busy}
                onChange={(e) => setSellerNtnCnic(e.target.value)}
              />
            </div>
            <div>
              <label className="text-xs font-medium text-text-secondary">Seller STRN (optional)</label>
              <input
                className={`${inputCls} mt-1`}
                placeholder="32-77-8761-234-56"
                value={sellerStrn}
                disabled={!canManage || busy}
                onChange={(e) => setSellerStrn(e.target.value)}
              />
            </div>
            <div>
              <label className="text-xs font-medium text-text-secondary">Registered Business Name</label>
              <input
                className={`${inputCls} mt-1`}
                value={sellerBusinessName}
                disabled={!canManage || busy}
                onChange={(e) => setSellerBusinessName(e.target.value)}
              />
            </div>
            <div>
              <label className="text-xs font-medium text-text-secondary">Registered Business Address</label>
              <input
                className={`${inputCls} mt-1`}
                placeholder="Street, City"
                value={sellerAddress}
                disabled={!canManage || busy}
                onChange={(e) => setSellerAddress(e.target.value)}
              />
            </div>

            {provider === "FBR_TIER1_POS" && (
              <div>
                <label className="text-xs font-medium text-text-secondary">Assigned POS ID</label>
                <input
                  className={`${inputCls} mt-1`}
                  placeholder="e.g. 123456"
                  value={posId}
                  disabled={!canManage || busy}
                  onChange={(e) => setPosId(e.target.value)}
                />
              </div>
            )}

            {environment === "SANDBOX" && (
              <div>
                <label className="text-xs font-medium text-text-secondary">Sandbox Scenario ID</label>
                <input
                  className={`${inputCls} mt-1`}
                  placeholder="SN001"
                  value={scenarioId}
                  disabled={!canManage || busy}
                  onChange={(e) => setScenarioId(e.target.value)}
                />
              </div>
            )}
          </div>

          <div className="grid sm:grid-cols-2 gap-3 pt-1">
            <div>
              <label className="text-xs font-medium text-text-secondary">
                {conn?.has_token
                  ? "Rotate Bearer Token / API Key (leave blank to keep current)"
                  : "Bearer Security Token / API Key"}
              </label>
              <input
                type="password"
                autoComplete="new-password"
                className={`${inputCls} mt-1`}
                placeholder={conn?.has_token ? `Stored (•••• ${conn.token_last4 ?? "****"})` : "Paste token from FBR IRIS portal"}
                value={bearerToken}
                disabled={!canManage || busy}
                onChange={(e) => setBearerToken(e.target.value)}
              />
            </div>
            <div>
              <label className="text-xs font-medium text-text-secondary">
                Client Certificate (optional: .pem, .crt, .pfx, max 64 KB)
              </label>
              <label
                className={cn(
                  "mt-1 flex items-center gap-2 px-3 py-2 rounded-xl border border-dashed border-border-default bg-bg-primary text-xs text-text-secondary transition-colors",
                  canManage && !busy ? "cursor-pointer hover:border-ai-300" : "opacity-60"
                )}
              >
                <Upload className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">
                  {certFilename || (conn?.cert_filename ? `Current: ${conn.cert_filename}` : "Choose certificate file")}
                </span>
                <input
                  type="file"
                  accept=".pem,.crt,.cer,.pfx,.p12"
                  className="hidden"
                  disabled={!canManage || busy}
                  onChange={(e) => void handleCertFile(e)}
                />
              </label>
            </div>
          </div>

          {certFilename && certFilename.toLowerCase().endsWith(".pem") && (
            <div>
              <label className="text-xs font-medium text-text-secondary">
                Private Key PEM (optional, stored encrypted in Vault)
              </label>
              <textarea
                rows={3}
                className={`${inputCls} mt-1 font-mono text-xs`}
                placeholder="-----BEGIN PRIVATE KEY-----"
                value={privateKeyPem}
                disabled={!canManage || busy}
                onChange={(e) => setPrivateKeyPem(e.target.value)}
              />
            </div>
          )}

          <label className="flex items-center gap-2 text-xs text-text-secondary">
            <input
              type="checkbox"
              checked={autoSubmit}
              disabled={!canManage || busy}
              onChange={(e) => setAutoSubmit(e.target.checked)}
              className="rounded border-border-default text-ai-600 focus:ring-ai-300"
            />
            <span>Auto-submit finalized invoices to FBR (default off: submit manually per invoice first)</span>
          </label>

          {error && (
            <p className="text-xs text-error-600 bg-error-50 rounded-xl px-3 py-2">{error}</p>
          )}
          {notice && (
            <p className="text-xs text-success-700 bg-success-50 rounded-xl px-3 py-2 flex items-center gap-1.5">
              <Check className="w-3.5 h-3.5 shrink-0" /> {notice}
            </p>
          )}

          {!canManage ? (
            <p className="text-[11px] text-text-muted">
              Only organization owners or admins can update or disconnect e-invoicing credentials.
            </p>
          ) : (
            <div className="flex flex-wrap items-center gap-2.5 pt-1">
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleConnect()}
                className="inline-flex items-center gap-1.5 px-4 py-2 btn-3d btn-shine rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-sm font-medium disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
              >
                <Link2 className="w-3.5 h-3.5" />
                {busy
                  ? "Verifying..."
                  : conn?.configured
                  ? "Save & Re-verify"
                  : "Test & Link Organization"}
              </button>

              {conn?.has_token && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleRetest()}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-border-default bg-bg-primary hover:bg-bg-surface text-xs font-medium text-text-primary disabled:opacity-40 transition-colors"
                >
                  <RefreshCw className="w-3.5 h-3.5" />
                  Re-test Connection
                </button>
              )}

              {conn?.configured && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleDisconnect()}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-error-200 bg-error-50 hover:bg-error-100 text-xs font-medium text-error-700 disabled:opacity-40 transition-colors"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  Disconnect
                </button>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
