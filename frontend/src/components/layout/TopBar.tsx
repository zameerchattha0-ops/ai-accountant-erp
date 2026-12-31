"use client";

import { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { createClient } from "@/lib/supabase/client";
import {
  clearOrgCache,
  setActiveOrgId,
  useOrg,
} from "@/lib/hooks/useOrg";
import { Building2, Check, ChevronDown, LogOut, Plus, Search, User } from "lucide-react";
import Image from "next/image";
import Modal from "@/components/shared/Modal";

export default function TopBar() {
  const [userName, setUserName] = useState("");
  const [showMenu, setShowMenu] = useState(false);
  const [showOrgMenu, setShowOrgMenu] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [newOrgName, setNewOrgName] = useState("");
  const [newOrgType, setNewOrgType] = useState("TRADING");
  const [creating, setCreating] = useState(false);
  const [createErr, setCreateErr] = useState<string | null>(null);
  const router = useRouter();

  const { org, orgs, switchOrg } = useOrg();
  const orgName = org?.name || "";
  const orgLogo = org?.logo_url || null;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const supabase = createClient();
      const { data: { session } } = await supabase.auth.getSession();
      const user = session?.user;
      if (!cancelled && user) {
        setUserName(user.user_metadata?.full_name || user.email || "User");
      }
    })();
    return () => { cancelled = true; };
  }, []);

  const handleLogout = async () => {
    await createClient().auth.signOut();
    clearOrgCache();
    router.push("/login");
  };

  const handleCreateOrg = async () => {
    if (!newOrgName.trim()) return;
    setCreating(true);
    setCreateErr(null);
    try {
      const supabase = createClient();
      const { data, error } = await supabase.rpc("create_organization", {
        p_name: newOrgName.trim(),
        p_business_type: newOrgType,
        p_base_currency_code: "PKR",
        p_country_code: "PK",
        p_timezone: "Asia/Karachi",
        p_fiscal_year_end_month: 6,
      });
      if (error) throw error;
      if (!data) throw new Error("Organization creation returned no id.");
      const newId = String(data);
      try {
        await supabase.rpc("apply_organization_onboarding", {
          p_organization_id: newId,
        });
      } catch {
        /* optional default COA bundles */
      }
      setActiveOrgId(newId);
      clearOrgCache();
      setCreateOpen(false);
      setNewOrgName("");
      window.location.reload();
    } catch (err) {
      setCreateErr(err instanceof Error ? err.message : "Could not create organization.");
    } finally {
      setCreating(false);
    }
  };

  return (
    <header className="h-14 w-full bg-bg-surface/70 backdrop-blur-xl border-b border-border-subtle flex items-center justify-between px-4 lg:px-6 shrink-0 print:hidden">
      <div className="relative flex items-center gap-3 min-w-0">
        {orgLogo ? (
          <Image
            src={orgLogo}
            alt={orgName || "Company logo"}
            width={480}
            height={96}
            priority
            className="h-11 w-auto max-w-[240px] object-contain object-left"
          />
        ) : null}

        {orgName && (
          <button
            type="button"
            onClick={() => setShowOrgMenu((v) => !v)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl hover:bg-bg-muted text-sm font-semibold text-text-primary transition-colors truncate max-w-[280px]"
            aria-label="Switch or create organization"
          >
            <Building2 className="w-4 h-4 text-ai-600 shrink-0" />
            <span className="truncate">{orgName}</span>
            <ChevronDown className="w-3.5 h-3.5 text-text-muted shrink-0" />
          </button>
        )}

        {showOrgMenu && (
          <>
            <div className="fixed inset-0 z-10" onClick={() => setShowOrgMenu(false)} />
            <div className="absolute left-0 top-full mt-1 w-64 bg-bg-surface rounded-xl shadow-lg border border-border-subtle py-1.5 z-20">
              <p className="px-3 py-1 text-[10px] font-semibold uppercase tracking-wider text-text-muted">
                Organizations
              </p>
              <div className="max-h-56 overflow-y-auto">
                {orgs.map((o) => {
                  const active = o.organization_id === org?.organization_id;
                  return (
                    <button
                      key={o.organization_id}
                      type="button"
                      onClick={() => {
                        setShowOrgMenu(false);
                        if (!active) switchOrg(o.organization_id);
                      }}
                      className="w-full flex items-center justify-between gap-2 px-3 py-2 text-xs text-left hover:bg-bg-muted transition-colors"
                    >
                      <span className="truncate font-medium text-text-primary">{o.name}</span>
                      {active && <Check className="w-3.5 h-3.5 text-emerald-600 shrink-0" />}
                    </button>
                  );
                })}
              </div>
              <div className="border-t border-border-subtle mt-1 pt-1">
                <button
                  type="button"
                  onClick={() => {
                    setShowOrgMenu(false);
                    setCreateErr(null);
                    setCreateOpen(true);
                  }}
                  className="w-full flex items-center gap-2 px-3 py-2 text-xs font-medium text-ai-600 hover:bg-bg-muted transition-colors"
                >
                  <Plus className="w-3.5 h-3.5" />
                  Create Organization
                </button>
              </div>
            </div>
          </>
        )}
      </div>

      <div className="flex items-center gap-1 shrink-0">
        <button
          onClick={() => window.dispatchEvent(new Event("app:open-command-menu"))}
          className="flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-bg-muted transition-colors"
          aria-label="Search pages (Ctrl+K)"
          title="Search pages — Ctrl+K"
        >
          <Search className="w-4 h-4" />
          <kbd className="hidden md:inline-block px-1 py-0.5 rounded border border-border-subtle text-[10px] leading-none">Ctrl K</kbd>
        </button>

        <div className="relative ml-1">
          <button
            onClick={() => setShowMenu(!showMenu)}
            className="flex items-center gap-2 px-2 py-1.5 rounded-xl text-sm hover:bg-bg-muted transition-colors"
          >
            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-ai-100 to-ai-200 flex items-center justify-center shadow-sm">
              <User className="w-4 h-4 text-ai-700" />
            </div>
            <div className="hidden md:flex flex-col items-start">
              <span className="text-sm font-medium text-text-primary max-w-28 truncate leading-tight">{userName}</span>
              <span className="text-[10px] text-text-muted leading-tight">Administrator</span>
            </div>
          </button>

          {showMenu && (
            <>
              <div className="fixed inset-0 z-10" onClick={() => setShowMenu(false)} />
              <div className="absolute right-0 top-full mt-1 w-48 bg-bg-surface rounded-xl shadow-lg border border-border-subtle py-1 z-20">
                <button
                  onClick={handleLogout}
                  className="w-full flex items-center gap-2 px-3 py-2 text-sm text-text-secondary hover:text-error-600 hover:bg-bg-muted transition-colors"
                >
                  <LogOut className="w-4 h-4" />
                  Sign Out
                </button>
              </div>
            </>
          )}
        </div>
      </div>

      <Modal open={createOpen} onClose={() => setCreateOpen(false)} title="Create Organization">
        <div className="space-y-3 text-xs">
          {createErr && <p className="text-error-600 bg-error-50 rounded-lg px-3 py-2">{createErr}</p>}
          <div>
            <label className="block text-text-muted mb-1">Organization Name</label>
            <input
              className="w-full px-3 py-2 rounded-xl border border-border-default bg-bg-primary text-sm"
              placeholder="e.g. Zameer Mart & Retail (Demo)"
              value={newOrgName}
              onChange={(e) => setNewOrgName(e.target.value)}
            />
          </div>
          <div>
            <label className="block text-text-muted mb-1">Business Type</label>
            <select
              className="w-full px-3 py-2 rounded-xl border border-border-default bg-bg-primary text-sm"
              value={newOrgType}
              onChange={(e) => setNewOrgType(e.target.value)}
            >
              <option value="TRADING">Retail / Trading</option>
              <option value="E_COMMERCE">E-Commerce</option>
              <option value="SERVICE_BUSINESS">Services / Agency</option>
              <option value="MANUFACTURING">Manufacturing</option>
              <option value="SOFTWARE_HOUSE">Software / IT</option>
              <option value="OTHER">Other / Agriculture</option>
            </select>
          </div>
          <button
            type="button"
            disabled={creating || !newOrgName.trim()}
            onClick={() => void handleCreateOrg()}
            className="w-full py-2.5 rounded-xl bg-ai-500 text-white font-medium disabled:opacity-40"
          >
            {creating ? "Creating..." : "Create & Switch Organization"}
          </button>
        </div>
      </Modal>
    </header>
  );
}
