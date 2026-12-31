import type { AgentResponse, UserRequest, ClarificationAnswer, ConfirmationDecision, ActivityFeed, SessionBundle, AgentProgress, OnboardingSchema, OnboardingAnalysis, OnboardingAnswer } from "@/lib/types/api";
import type { AssetCategory, FixedAsset, Project } from "@/lib/types/entities";

import { createClient } from "@/lib/supabase/client";

// Same-origin by default: on Vercel the FastAPI backend is served under
// /api/* of the same domain (see vercel.json "services"). For local dev set
// NEXT_PUBLIC_API_URL=http://localhost:8000 in frontend/.env.local.
const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";

class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

// Module-level Supabase client singleton to avoid redundant factory calls
let _supabaseClientInstance: ReturnType<typeof createClient> | null = null;
function getSupabaseClient() {
  if (!_supabaseClientInstance) {
    _supabaseClientInstance = createClient();
  }
  return _supabaseClientInstance;
}

// In-flight GET request deduplication map to prevent flooding slow networks
const _inFlightRequests = new Map<string, Promise<unknown>>();

async function fetchApi<T>(path: string, options: RequestInit = {}): Promise<T> {
  const method = (options.method || "GET").toUpperCase();
  const isGet = method === "GET";

  // If an identical GET is already in-flight over poor networks, share the promise
  if (isGet && _inFlightRequests.has(path)) {
    return _inFlightRequests.get(path) as Promise<T>;
  }

  const supabase = getSupabaseClient();

  async function doFetch(): Promise<T> {
    const { data: { session } } = await supabase.auth.getSession();
    const token = session?.access_token;

    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      ...(options.headers as Record<string, string> || {}),
    };

    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    if (typeof window !== "undefined") {
      const activeOrgId = window.localStorage.getItem("erp_active_org_id");
      if (activeOrgId) {
        headers["X-Organization-Id"] = activeOrgId;
      }
    }

    const res = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers,
    });

    if (!res.ok) {
      const body = await res.text();
      let cleanMsg = body || res.statusText;
      if (body) {
        try {
          const parsed = JSON.parse(body) as { detail?: unknown; message?: unknown; error?: unknown };
          if (typeof parsed?.detail === "string" && parsed.detail.trim()) {
            cleanMsg = parsed.detail;
          } else if (typeof parsed?.message === "string" && parsed.message.trim()) {
            cleanMsg = parsed.message;
          } else if (typeof parsed?.error === "string" && parsed.error.trim()) {
            cleanMsg = parsed.error;
          }
        } catch {
          // Keep plain text response if not JSON
        }
      }
      throw new ApiError(res.status, cleanMsg);
    }

    return res.json();
  }

  const exec = (async () => {
    try {
      return await doFetch();
    } catch (err) {
      const is401 = err instanceof ApiError && err.status === 401;
      if (!is401) throw err;
      const { data } = await supabase.auth.refreshSession();
      if (!data.session) throw err;
      return doFetch();
    } finally {
      if (isGet) {
        _inFlightRequests.delete(path);
      }
    }
  })();

  if (isGet) {
    _inFlightRequests.set(path, exec);
  }

  return exec;
}

/* ---- AI Endpoints ---- */

export async function aiExecute(request: UserRequest): Promise<AgentResponse> {
  return fetchApi<AgentResponse>("/api/ai/execute", {
    method: "POST",
    body: JSON.stringify(request),
  });
}
export async function aiClarify(answer: ClarificationAnswer): Promise<AgentResponse> {
  return fetchApi<AgentResponse>("/api/ai/clarify", {
    method: "POST",
    body: JSON.stringify(answer),
  });
}

export async function aiConfirm(decision: ConfirmationDecision): Promise<AgentResponse> {
  return fetchApi<AgentResponse>("/api/ai/confirm", {
    method: "POST",
    body: JSON.stringify(decision),
  });
}

/**
 * This user's AI-activity feed.
 *
 * `counts` and `total` always cover the WHOLE loaded feed; `query` and `status`
 * narrow `items` only — so a filter can never make the counts beside it lie.
 *
 * The default page is BOUNDED (production request 2026-10-08 "remove extra
 * load"): real feeds sit far below it, so the common load is one small
 * response — and beyond it the API's honest `truncated` flag already switches
 * the page to server-side search, so nothing is lost by not asking for 1000.
 */
export async function aiGetSessions(
  limit = 300,
  query = "",
  status = "ALL"
): Promise<ActivityFeed> {
  const params = new URLSearchParams({
    limit: String(limit),
    query,
    status,
  });
  return fetchApi<ActivityFeed>(`/api/ai/sessions?${params.toString()}`);
}

/**
 * Polls the REAL, user-safe reasoning progress for an in-flight execution.
 * The conversation_id is the client-generated request id passed to aiExecute.
 */
export async function aiProgress(conversationId: string): Promise<AgentProgress> {
  return fetchApi(
    `/api/ai/progress?conversation_id=${encodeURIComponent(conversationId)}`
  );
}

export async function aiGetSession(sessionId: string): Promise<SessionBundle> {
  return fetchApi<SessionBundle>(`/api/ai/sessions/${sessionId}`);
}

/**
 * resume-by-conversation. Returns the latest NON-TERMINAL
 * execution session (status PENDING / PLANNING / EXECUTING) for this
 * user+org so a browser refresh mid-run can reattach the progress view.
 */
export interface ActiveSessionInfo {
  found: boolean;
  session: {
    session_id: string;
    conversation_id: string | null;
    status: string;
    current_phase: string | null;
    created_at: string | null;
    /** Last control-plane write (backend ages stranded runs out on this). */
    updated_at?: string | null;
    age_seconds?: number | null;
  } | null;
}

export async function latestActiveSession(): Promise<ActiveSessionInfo> {
  return fetchApi("/api/ai/sessions/latest-active");
}

/**
 * Cancel the user's in-flight run (production request 2026-10-08: "where is
 * the button to cancel the ongoing request?").
 *
 * The control plane marks the session CANCELLED — the executor refuses
 * further mutations, the terminal guard stops the status being rewritten,
 * reattach stops, and the AI-Activity feed never shows it.  `cancelled:
 * false` means the run had already FINISHED while the click was in flight:
 * its real outcome stands (a finished run is history, never rewritten).
 */
export interface CancelRunResult {
  cancelled: boolean;
  status: string;
  /** The cancelled session — null when the run was still a QUEUED job. */
  session_id: string | null;
  /** Set when cancel landed BEFORE a worker claimed the run (L2). */
  job_id?: string | null;
}

export async function aiCancelRun(payload: {
  conversation_id?: string;
  session_id?: string;
}): Promise<CancelRunResult> {
  return fetchApi<CancelRunResult>("/api/ai/sessions/cancel", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/* ---- Catalogue (products & services) -------------------------------------
 *
 * The page goes through the API rather than querying Supabase directly (the
 * customers page does that) for three reasons spelled out in app/main.py:
 * the item CODE is generated server-side by an RPC, the delete rule needs a
 * cross-table usage check, and validation must live in one place so the page
 * and the agent can never disagree.  Both kinds share the same four calls.
 */
export type CatalogueKind = "products" | "services";

export interface CatalogueItem {
  id: string;
  name: string;
  description: string | null;
  is_active: boolean;
  /** Products: "PRD-0001". Services: "SRV-0001". */
  product_code?: string;
  service_code?: string;
  /** Products */
  unit?: string | null;
  is_stock_tracked?: boolean;
  unit_price?: number | null;
  cost_price?: number | null;
  hs_code?: string | null;
  fbr_uom?: string | null;
  default_sale_type?: string | null;
  sro_schedule_no?: string | null;
  /** Live units on hand from the perpetual stock ledger (products only).
   *  null = not stock-tracked (no units concept); a tracked item with no
   *  movements yet is 0. Derived at read time, never cached. */
  quantity_on_hand?: number | null;
  opening_quantity?: number | null;
  purchased_quantity?: number | null;
  sold_quantity?: number | null;
  average_cost?: number | null;
  valuation?: number | null;
  qty_on_hand?: number | null;
  qty_inbound_transit?: number | null;
  qty_requisitioned?: number | null;
  qty_reserved?: number | null;
  qty_customer_premises?: number | null;
  qty_available?: number | null;
  /** Services */
  billing_unit?: string;
  standard_rate?: number | null;
  cost_rate?: number | null;
  revenue_account_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface CatalogueCounts {
  total: number;
  active: number;
  inactive: number;
}

export interface CatalogueList {
  items: CatalogueItem[];
  counts: CatalogueCounts;
  status: string;
}

export interface CatalogueMutation {
  item: CatalogueItem;
  reused?: boolean;
}

export async function catalogueList(
  kind: CatalogueKind,
  params: { query?: string; status?: string } = {}
): Promise<CatalogueList> {
  const search = new URLSearchParams();
  if (params.query) search.set("query", params.query);
  if (params.status) search.set("status", params.status);
  const qs = search.toString();
  return fetchApi<CatalogueList>(`/api/catalogue/${kind}${qs ? `?${qs}` : ""}`);
}

export async function catalogueCreate(
  kind: CatalogueKind,
  payload: Record<string, unknown>
): Promise<CatalogueMutation> {
  return fetchApi<CatalogueMutation>(`/api/catalogue/${kind}`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function catalogueUpdate(
  kind: CatalogueKind,
  id: string,
  payload: Record<string, unknown>
): Promise<CatalogueMutation> {
  return fetchApi<CatalogueMutation>(`/api/catalogue/${kind}/${id}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

/** Soft delete / reactivate — history keeps resolving the item. */
export async function catalogueSetActive(
  kind: CatalogueKind,
  id: string,
  active: boolean
): Promise<CatalogueMutation> {
  return fetchApi<CatalogueMutation>(`/api/catalogue/${kind}/${id}/status`, {
    method: "POST",
    body: JSON.stringify({ active }),
  });
}

/** Hard delete — the API refuses (409) while any document references the item. */
export interface StockMovement {
  id: string;
  product_id?: string;
  product_name?: string | null;
  sku?: string | null;
  unit?: string | null;
  direction: "RECEIPT" | "ISSUE";
  quantity: number;
  unit_cost: number;
  valuation?: number;
  source_type: string | null;
  movement_date: string | null;
  description: string | null;
  created_at: string;
}

export async function catalogueProductMovements(
  productId: string
): Promise<StockMovement[]> {
  return fetchApi<StockMovement[]>(`/api/catalogue/products/${productId}/movements`);
}

export async function catalogueAllMovements(
  limit: number = 200
): Promise<StockMovement[]> {
  return fetchApi<StockMovement[]>(`/api/catalogue/movements?limit=${limit}`);
}

export async function catalogueDelete(
  kind: CatalogueKind,
  id: string
): Promise<{ deleted: boolean }> {
  return fetchApi<{ deleted: boolean }>(`/api/catalogue/${kind}/${id}`, {
    method: "DELETE",
  });
}

/* ---- background runs ---- */

export interface EnqueueJobResult {
  queued: boolean;
  job_id: string;
  conversation_id: string | null;
}

export async function aiEnqueueJob(request: UserRequest): Promise<EnqueueJobResult> {
  return fetchApi("/api/ai/jobs", {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export interface AiJobStatus {
  job_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  conversation_id: string | null;
  result: AgentResponse | null;
  error: string | null;
  created_at: string;
}

export async function aiGetJob(jobId: string): Promise<AiJobStatus> {
  return fetchApi(`/api/ai/jobs/${jobId}`);
}

/** True when *err* is an ApiError carrying HTTP *status* (e.g. 404 from
 *  an older backend without the jobs endpoint). */
export function isApiErrorWithStatus(err: unknown, status: number): boolean {
  return (
    err instanceof Error &&
    typeof (err as unknown as { status?: unknown }).status === "number" &&
    (err as unknown as { status: number }).status === status
  );
}

export interface BackgroundJobHandlers {
  enqueue: () => Promise<EnqueueJobResult>;
  getJob: (jobId: string) => Promise<AiJobStatus>;
  onResult: (res: AgentResponse) => void;
  onError: (message: string) => void;
  onStalled: (jobId: string) => void;
  /** The job reached CANCELLED (cancel-before-claim, or another surface
   *  cancelled it). Without this the poll loop would spin for ever —
   *  CANCELLED matches none of the other terminal branches. */
  onCancelled?: () => void;
  /** Poll cadence and stall window (injectable for tests). */
  pollIntervalMs?: number;
  stallAfterMs?: number;
  sleep?: (ms: number) => Promise<void>;
}

const defaultSleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/**
 * enqueue an AI run and poll it to a terminal state.
 * SUCCEEDED renders the result card, FAILED surfaces the error, and a
 * QUEUED job no worker claims within the stall window triggers the
 * one-click "run in foreground instead" offer. The jobs endpoint is
 * consulted via the injected handlers so older backends can 404.
 */
export async function runBackgroundJob(
  h: BackgroundJobHandlers
): Promise<void> {
  const wait = h.sleep ?? defaultSleep;
  const interval = h.pollIntervalMs ?? 2_000;
  const stallAfter = h.stallAfterMs ?? 90_000;
  const job = await h.enqueue();
  const startedAt = Date.now();
  for (; ;) {
    await wait(interval);
    const status = await h.getJob(job.job_id);
    if (status.status === "SUCCEEDED" && status.result) {
      h.onResult(status.result);
      return;
    }
    if (status.status === "FAILED") {
      h.onError(status.error || "The background run failed.");
      return;
    }
    if (status.status === "CANCELLED") {
      // Terminal: the run was cancelled (this tab's Cancel, or another
      // surface).  Stop polling — never spin on a state we handle here.
      h.onCancelled?.();
      return;
    }
    if (status.status === "QUEUED" && Date.now() - startedAt > stallAfter) {
      h.onStalled(job.job_id);
      return;
    }
  }
}

/* ---- SSE streaming execution ---- */

export interface StreamEvents {
  onStep?: (step: {
    step_type: string;
    phase?: string | null;
    status?: string | null;
    created_at?: string | null;
    execution_id?: string | null;
  }) => void;
  onChunk?: (delta: string) => void;
}

/* P2-⑪: serverless cold start happens BEFORE the server's started_at —
 * the browser is the only place TTFB can see it. Fire-and-forget report;
 * observability only, never blocks or fails the request. */
async function reportClientTtfb(args: {
  executionId: string;
  ttfbMs: number;
  transport: string;
  token?: string;
}): Promise<void> {
  try {
    await fetch(`${API_BASE}/api/ai/client-timing`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(args.token ? { Authorization: `Bearer ${args.token}` } : {}),
      },
      body: JSON.stringify({
        execution_id: args.executionId,
        ttfb_ms: Math.max(0, Math.round(args.ttfbMs)),
        transport: args.transport,
      }),
    });
  } catch {
    /* observability only */
  }
}

/**
 * Runs the agent over the SSE endpoint. Resolves with the FINAL
 * AgentResponse once verification completed; every recorded reasoning
 * step is delivered to onStep as it lands. Falls back to the plain
 * POST endpoint when the stream cannot even be opened (older backend).
 */
export async function aiExecuteStream(
  request: UserRequest,
  events?: StreamEvents
): Promise<AgentResponse> {
  const { createClient } = await import("@/lib/supabase/client");
  const supabase = createClient();
  const { data: { session } } = await supabase.auth.getSession();
  const token = session?.access_token;
  const startedAt = performance.now();

  const activeOrgId = typeof window !== "undefined" ? window.localStorage.getItem("erp_active_org_id") : null;
  const res = await fetch(`${API_BASE}/api/ai/execute-stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(activeOrgId ? { "X-Organization-Id": activeOrgId } : {}),
    },
    body: JSON.stringify(request),
  });

  if (!res.ok || !res.body) {
    // Older backend without the SSE route - fall back to the plain call.
    const fallback = await aiExecute(request);
    // Guard: AgentResponse.execution_id is optional (string | undefined);
    // only report TTFB when the id actually came back.
    if (fallback.execution_id) {
      void reportClientTtfb({
        executionId: fallback.execution_id,
        ttfbMs: performance.now() - startedAt,
        transport: "inline",
        token,
      });
    }
    return fallback;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  // Wrapped in an object so TypeScript's closure analysis cannot narrow
  // `final` to `null` (it is assigned inside handleEvent).
  const state = {
    final: null as AgentResponse | null,
    firstByteAt: null as number | null,
    ttfbReported: false,
  };

  const maybeReportTtfb = (executionId?: string | null) => {
    if (state.ttfbReported || state.firstByteAt === null || !executionId) return;
    state.ttfbReported = true;
    void reportClientTtfb({
      executionId,
      ttfbMs: state.firstByteAt - startedAt,
      transport: "sse",
      token,
    });
  };

  const handleEvent = (raw: string) => {
    const lines = raw.split("\n");
    let event = "message";
    let data = "";
    for (const line of lines) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data += line.slice(5).trim();
    }
    if (!data) return;
    if (event === "step") {
      try {
        const parsed = JSON.parse(data);
        events?.onStep?.(parsed);
        // P2-⑪: the FIRST-BYTE instant is frozen above; report TTFB once a
        // DB-backed step event carries the execution_id (the instant-ack
        // RECEIVED event predates session creation).
        maybeReportTtfb(parsed?.execution_id);
      } catch {
        /* malformed step - ignore */
      }
    } else if (event === "chunk") {
      try {
        const parsed = JSON.parse(data);
        if (parsed && typeof parsed.delta === "string") {
          events?.onChunk?.(parsed.delta);
        }
      } catch {
        /* malformed chunk - ignore */
      }
    } else if (event === "final") {
      try {
        state.final = JSON.parse(data) as AgentResponse;
        maybeReportTtfb(state.final?.execution_id);
      } catch {
        /* malformed final - handled by null check below */
      }
    }
  };

  for (; ;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (state.firstByteAt === null) state.firstByteAt = performance.now();
    buffer += decoder.decode(value, { stream: true });
    let idx: number;
    // SSE messages are separated by a blank line.
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const raw = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      handleEvent(raw);
    }
  }

  if (!state.final) {
    // Stream ended without a final event - falling back to a sync call is
    // unsafe (the run already happened), so surface an honest error.
    throw new Error("The AI stream ended without a result. Try again.");
  }
  return state.final;
}

/* ---- Organization onboarding (AI-assisted first-time setup) ---- */

/**
 * Real backend-compatible onboarding choices: business types with the chart
 * each one produces, supported currencies, required fields and the optional
 * account bundles. Read from the backend contract, never hard-coded, so the
 * UI cannot offer a choice the backend rejects.
 */
export async function onboardingSchema(businessType?: string): Promise<OnboardingSchema> {
  const query = businessType ? `?business_type=${encodeURIComponent(businessType)}` : "";
  return fetchApi<OnboardingSchema>(`/api/onboarding/schema${query}`);
}

/**
 * Ask the assistant to turn a plain-language business description into an
 * onboarding PROPOSAL. Nothing is created: the result is reviewed (and
 * edited) by the user before the organization is created.
 */
export async function aiAnalyzeOrganization(payload: {
  description: string;
  business_type?: string | null;
  answers?: OnboardingAnswer[];
  history?: { role: "user" | "assistant"; content: string }[];
}): Promise<OnboardingAnalysis> {
  return fetchApi<OnboardingAnalysis>("/api/onboarding/analyze", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/* ---- Fixed Assets (the asset register) ---- */

export interface FixedAssetSummary {
  purchase_cost: number;
  accumulated_depreciation: number;
  book_value: number;
}

export interface FixedAssetRegister {
  items: FixedAsset[];
  /** Counts per asset_status, plus "ALL" — computed over the whole register. */
  counts: Record<string, number>;
  summary: FixedAssetSummary;
  status: string;
}

/**
 * The register. Counts and the summary always cover EVERY asset; `query` and
 * `status` narrow the returned rows only.
 */
export async function listFixedAssets(
  query = "",
  status = "ALL"
): Promise<FixedAssetRegister> {
  const params = new URLSearchParams({ query, status });
  return fetchApi<FixedAssetRegister>(`/api/fixed-assets?${params.toString()}`);
}

export interface RegisterFixedAssetPayload {
  name: string;
  purchase_cost: number;
  purchase_date?: string;
  payment_method?: string;
  /**
   * Explicit settlement ledger (the cash/bank picker). When omitted the
   * backend follows `payment_method`: CASH credits cash-on-hand, every other
   * treatment credits the configured bank account.
   */
  payment_account_id?: string | null;
  supplier_name?: string | null;
  /** Explicit ASSET account pick (the form's picker); omitted = name match. */
  asset_account_id?: string | null;
  useful_life_years?: number | null;
  depreciation_method?: string;
  salvage_value?: number;
  description?: string | null;
  /** Category whose defaults (life / method / GL accounts) the form carried. */
  category_id?: string | null;
  /**
   * The form's GL picks. Sent when chosen; the backend still resolves them
   * deterministically when omitted, so a blank field is never an error.
   */
  depreciation_expense_account_id?: string | null;
  accumulated_depreciation_account_id?: string | null;
}

/**
 * Register (capitalise) an asset. The backend creates the record AND posts
 * the acquisition journal — the browser never writes a journal itself.
 */
export async function registerFixedAsset(
  payload: RegisterFixedAssetPayload
): Promise<{ item: FixedAsset }> {
  return fetchApi<{ item: FixedAsset }>("/api/fixed-assets", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** Post one depreciation charge (blank amount = the period's own pro-rata). */
export async function recordAssetDepreciation(
  assetId: string,
  payload: {
    depreciation_amount?: number | null;
    transaction_date?: string;
    /** Explicit GL picks (used when the asset row carries none). */
    depreciation_expense_account_id?: string | null;
    accumulated_depreciation_account_id?: string | null;
  }
): Promise<{
  item: FixedAsset & {
    /**
     * The period the charge covered: acquisition (or the last charge) → the
     * charge date, computed by the backend.
     */
    depreciation_period?: {
      from: string;
      to: string;
      days: number;
      basis: string;
    };
    /**
     * The journal IS posted and the book value IS updated; this is set only
     * when a sub-ledger row (schedule / audit trail) could not be written.
     */
    bookkeeping_warning?: string | null;
    /**
     * The asset's accumulated depreciation exceeds the total in its
     * depreciation trail (a charge posted without a schedule row) — this
     * charge's period may overlap that earlier one.
     */
    trail_warning?: string | null;
  };
}> {
  return fetchApi<{ item: FixedAsset }>(
    `/api/fixed-assets/${assetId}/depreciation`,
    { method: "POST", body: JSON.stringify(payload) }
  );
}

/** Dispose of / sell / write off an asset (posts the disposal journal). */
export async function disposeFixedAsset(
  assetId: string,
  payload: {
    disposal_amount?: number;
    disposal_type?: string;
    transaction_date?: string;
    gain_loss_account_id?: string;
  }
): Promise<{ item: FixedAsset }> {
  return fetchApi<{ item: FixedAsset }>(`/api/fixed-assets/${assetId}/dispose`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/* ---- Asset categories (configuration: default life / method / GL accounts) ---- */

export interface AssetCategoryPayload {
  name: string;
  description?: string | null;
  default_useful_life_years?: number | null;
  default_depreciation_method?: string;
  default_asset_account_id?: string | null;
  default_depreciation_expense_account_id?: string | null;
  default_accumulated_depreciation_account_id?: string | null;
}

/** The categories the register form prefills from. */
export async function listFixedAssetCategories(): Promise<{
  items: AssetCategory[];
}> {
  return fetchApi<{ items: AssetCategory[] }>("/api/fixed-assets/categories");
}

/** Create a category (409 when the name is taken or the policy is invalid). */
export async function createFixedAssetCategory(
  payload: AssetCategoryPayload
): Promise<{ item: AssetCategory }> {
  return fetchApi<{ item: AssetCategory }>("/api/fixed-assets/categories", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** Edit a category's defaults. */
export async function updateFixedAssetCategory(
  categoryId: string,
  payload: Partial<AssetCategoryPayload>
): Promise<{ item: AssetCategory }> {
  return fetchApi<{ item: AssetCategory }>(
    `/api/fixed-assets/categories/${categoryId}`,
    { method: "PATCH", body: JSON.stringify(payload) }
  );
}

/* ---- Projects ---- */

/** A customer as the project form's picker needs it (id + display name). */
export interface ProjectCustomer {
  id: string;
  name: string;
}

/** Register-wide totals for the page's KPI tiles (never the current filter). */
export interface ProjectSummary {
  budget: number;
  revenue: number;
  costs: number;
  gross_profit: number;
}

/**
 * A register row: the project plus its ``v_project_profitability`` columns.
 * A project with no posted journal lines reads 0 (the view LEFT JOINs), never
 * a hole, and ``margin_percent`` is null when there is no revenue to divide by.
 */
export interface ProjectRow extends Project {
  /** The linked customer's name, or null (none linked / lookup unavailable). */
  customer_name: string | null;
  revenue: number;
  costs: number;
  gross_profit: number;
  margin_percent: number | null;
}

export interface ProjectRegister {
  items: ProjectRow[];
  /** Counts per project_status, plus "ALL" — computed over the whole register. */
  counts: Record<string, number>;
  summary: ProjectSummary;
  customers: ProjectCustomer[];
  /** The register size the counts/summary describe (== items.length normally). */
  total: number;
  /**
   * True when the read page filled: ``items`` (and the counts/summary) describe
   * only the rows read, so the page must SAY SO rather than imply completeness.
   */
  truncated: boolean;
  /**
   * Lookups that failed, e.g. ``["profitability"]`` / ``["customers"]``. The
   * related figures are UNKNOWN — the page shows "—", never a bare 0.
   */
  degraded: string[];
  status: string;
}

/**
 * The register. Counts, the summary and the customer list always cover EVERY
 * project; `query` and `status` narrow the returned rows only.
 */
export async function listProjects(
  query = "",
  status = "ALL"
): Promise<ProjectRegister> {
  const params = new URLSearchParams({ query, status });
  return fetchApi<ProjectRegister>(`/api/projects?${params.toString()}`);
}

export interface ProjectPayload {
  name: string;
  description?: string | null;
  customer_id?: string | null;
  status?: string;
  billing_type?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  budget?: number | null;
  /** Only honoured on create; the org's base currency is sent by the page. */
  currency_code?: string;
}

/** Create a project — the server derives ``project_code`` when none is sent. */
export async function createProject(
  payload: ProjectPayload
): Promise<{ item: Project }> {
  return fetchApi<{ item: Project }>("/api/projects", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** ``project_code`` is an identifier other documents cite — never editable. */
export type ProjectUpdate = Omit<ProjectPayload, "currency_code">;

/** Edit a project (only editable fields; the id comes from the path). */
export async function updateProject(
  projectId: string,
  payload: ProjectUpdate
): Promise<{ item: Project }> {
  return fetchApi<{ item: Project }>(`/api/projects/${projectId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

/* ---- Health ---- */

export async function healthCheck(): Promise<{ status: string; version: string }> {
  return fetchApi("/api/health");
}

/* ---- Purchase Orders & Multi-State Pipeline ---- */

export interface PurchaseOrderItem {
  id?: string;
  line_number?: number;
  product_id?: string | null;
  description: string;
  quantity: number;
  unit_price: number;
  tax_rate_id?: string | null;
  tax_amount?: number;
  line_total?: number;
}

export interface PurchaseOrderChainNode {
  id: string;
  doc_number: string;
  stage: "RFQ" | "ORDERED" | "RECEIVED" | "BILLED" | "PAID";
  status: string;
  record_type: "ORDER" | "BILL" | "PAYMENT";
  order_date?: string | null;
  total: number;
  is_current?: boolean;
}

export interface PurchaseOrder {
  id: string;
  organization_id: string;
  po_number: string;
  record_type?: "ORDER" | "BILL";
  bill_id?: string | null;
  bill_status?: string | null;
  accrual_bill_id?: string | null;
  accrual_bill_number?: string | null;
  accrual_bill_status?: string | null;
  accrual_journal_entry_id?: string | null;
  payment_id?: string | null;
  payment_number?: string | null;
  payment_method?: string | null;
  bank_account_id?: string | null;
  cash_account_id?: string | null;
  supplier_id?: string | null;
  supplier_name?: string;
  supplier_email?: string;
  supplier_phone?: string;
  status: "RFQ" | "ORDERED" | "RECEIVED" | "BILLED" | "CANCELLED";
  order_date: string;
  expected_delivery_date?: string | null;
  currency_code: string;
  subtotal: number;
  tax_total: number;
  total: number;
  notes?: string | null;
  terms?: string | null;
  item_summary?: string | null;
  description?: string | null;
  parent_order_id?: string | null;
  source_rfq_id?: string | null;
  source_po_id?: string | null;
  source_grn_id?: string | null;
  source_order_id?: string | null;
  parent_po_number?: string | null;
  source_rfq_number?: string | null;
  source_po_number?: string | null;
  source_grn_number?: string | null;
  promoted_to_order_id?: string | null;
  promoted_to_po_number?: string | null;
  promoted_to_status?: string | null;
  promoted_to_bill_id?: string | null;
  promoted_to_bill_number?: string | null;
  promoted_to_bill_status?: string | null;
  promoted_at?: string | null;
  is_promoted?: boolean;
  chain?: PurchaseOrderChainNode[];
  items?: PurchaseOrderItem[];
  created_at: string;
  updated_at: string;
}

export interface PurchaseOrderPaymentOptions {
  bank_accounts: Array<{
    id: string;
    account_name: string;
    bank_name: string;
    account_number_masked?: string | null;
    currency_code?: string;
    is_default?: boolean;
  }>;
  cash_accounts: Array<{
    id: string;
    name: string;
    currency_code?: string;
  }>;
  wht_rates?: Record<string, { rate: number; label: string; description?: string }>;
}

export async function purchaseOrderPaymentOptions(): Promise<PurchaseOrderPaymentOptions> {
  return fetchApi<PurchaseOrderPaymentOptions>("/api/purchases/orders/payment-options");
}

export async function purchaseOrderList(
  status = "ALL",
  query = ""
): Promise<{ orders: PurchaseOrder[]; status: string }> {
  const params = new URLSearchParams({ status, query });
  return fetchApi<{ orders: PurchaseOrder[]; status: string }>(`/api/purchases/orders?${params.toString()}`);
}

export async function purchaseOrderCreate(
  payload: Partial<PurchaseOrder>
): Promise<{ order: PurchaseOrder }> {
  return fetchApi<{ order: PurchaseOrder }>("/api/purchases/orders", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function purchaseOrderGet(
  orderId: string
): Promise<{ order: PurchaseOrder }> {
  return fetchApi<{ order: PurchaseOrder }>(`/api/purchases/orders/${orderId}`);
}

export interface PurchaseOrderStatusPayload {
  payment_method?: string;
  bank_account_id?: string | null;
  cash_account_id?: string | null;
  bank_name?: string | null;
  payment_date?: string | null;
  payment_reference?: string | null;
  wht_rate_percent?: number | null;
  wht_amount?: number | null;
}

export async function purchaseOrderStatusUpdate(
  orderId: string,
  status: string,
  autoReceiveStock = true,
  autoCreateBill = false,
  paymentOptions?: PurchaseOrderStatusPayload
): Promise<{ order: PurchaseOrder }> {
  return fetchApi<{ order: PurchaseOrder }>(`/api/purchases/orders/${orderId}/status`, {
    method: "POST",
    body: JSON.stringify({
      status,
      auto_receive_stock: autoReceiveStock,
      auto_create_bill: autoCreateBill,
      ...(paymentOptions || {}),
    }),
  });
}

export async function cataloguePipeline(): Promise<{ pipeline: Record<string, unknown> }> {
  return fetchApi<{ pipeline: Record<string, unknown> }>("/api/catalogue/pipeline");
}

export interface ConversationSummary {
  conversation_id: string;
  title: string;
  last_message: string;
  updated_at: string;
  turn_count: number;
  last_status: string;
}

export interface ConversationTurn {
  id: string;
  role: "user" | "assistant";
  content: string;
  session_id?: string;
  status?: string;
  created_at?: string;
  living_draft?: Record<string, unknown> | null;
  simulations?: Array<Record<string, unknown>> | null;
  interactive_artifacts?: Array<Record<string, unknown>> | null;
}

export async function aiListConversations(): Promise<{ conversations: ConversationSummary[] }> {
  return fetchApi<{ conversations: ConversationSummary[] }>("/api/ai/conversations");
}

export async function aiGetConversation(
  conversationId: string
): Promise<{ conversation_id: string; turns: ConversationTurn[] }> {
  return fetchApi<{ conversation_id: string; turns: ConversationTurn[] }>(
    `/api/ai/conversations/${encodeURIComponent(conversationId)}`
  );
}

/* ---- E-Invoicing Onboarding (FBR / PRAL DI + Licensed Integrator) ---- */

export type EinvoicingProvider = "FBR_PRAL_DI" | "FBR_TIER1_POS" | "LICENSED_INTEGRATOR";
export type EinvoicingEnvironment = "SANDBOX" | "PRODUCTION";
export type EinvoicingLinkStatus =
  | "NOT_CONFIGURED"
  | "PENDING_VERIFICATION"
  | "LINKED"
  | "ERROR"
  | "REVOKED";

export interface EinvoicingConnection {
  configured: boolean;
  id?: string | null;
  provider: EinvoicingProvider;
  environment: EinvoicingEnvironment;
  status: EinvoicingLinkStatus;
  api_base_url?: string | null;
  seller_ntn_cnic: string;
  seller_strn?: string | null;
  seller_business_name: string;
  seller_province: string;
  seller_address: string;
  pos_id?: string | null;
  default_scenario_id?: string | null;
  has_token: boolean;
  token_last4?: string | null;
  has_certificate: boolean;
  has_private_key: boolean;
  cert_filename?: string | null;
  cert_fingerprint?: string | null;
  cert_expires_at?: string | null;
  auto_submit: boolean;
  last_verified_at?: string | null;
  last_error?: string | null;
  updated_at?: string | null;
}

export interface EinvoicingConnectPayload {
  provider: EinvoicingProvider;
  environment: EinvoicingEnvironment;
  api_base_url?: string;
  seller_ntn_cnic: string;
  seller_strn?: string;
  seller_business_name: string;
  seller_province: string;
  seller_address: string;
  pos_id?: string;
  default_scenario_id?: string;
  bearer_token?: string;
  certificate_base64?: string;
  cert_filename?: string;
  private_key_pem?: string;
  auto_submit?: boolean;
  verify_now?: boolean;
}

export async function getEinvoicingStatus(): Promise<{ connection: EinvoicingConnection }> {
  return fetchApi<{ connection: EinvoicingConnection }>("/api/einvoicing/status");
}

export async function connectEinvoicing(
  payload: EinvoicingConnectPayload
): Promise<{ connection: EinvoicingConnection }> {
  return fetchApi<{ connection: EinvoicingConnection }>("/api/einvoicing/connect", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function testEinvoicingConnection(): Promise<{
  ok: boolean;
  error?: string | null;
  connection: EinvoicingConnection;
}> {
  return fetchApi("/api/einvoicing/test", { method: "POST" });
}

export async function disconnectEinvoicing(): Promise<{ connection: EinvoicingConnection }> {
  return fetchApi<{ connection: EinvoicingConnection }>("/api/einvoicing/disconnect", {
    method: "POST",
  });
}

export async function submitInvoiceToFbr(invoiceId: string): Promise<{
  ok?: boolean;
  already_submitted?: boolean;
  fbr_status: string;
  fbr_invoice_number?: string | null;
  fbr_qr_payload?: string | null;
  error?: string | null;
  submission_id?: string | null;
}> {
  return fetchApi(`/api/invoices/${encodeURIComponent(invoiceId)}/submit-fbr`, {
    method: "POST",
  });
}

/* ---- AI-Assisted CSV / Excel ERP Import (Local-First Batched) ---- */

export type ImportEntityType =
  | "CHART_OF_ACCOUNTS"
  | "CUSTOMERS"
  | "SUPPLIERS"
  | "PRODUCTS"
  | "OPENING_BALANCES"
  | "FIXED_ASSETS"
  | "INVOICES"
  | "PURCHASE_BILLS"
  | "JOURNAL_ENTRIES";

export interface ImportHeaderAnalysis {
  entity_type: ImportEntityType;
  headers: string[];
  allowed_fields: string[];
  required_fields: string[];
  proposed_mapping: Record<string, string>;
  missing_required_fields: string[];
  mapping_source: "deterministic" | "ai_assisted";
}

export interface ImportJobRecord {
  id: string;
  entity_type: ImportEntityType;
  filename: string;
  status: string;
  total_rows: number;
  validated_rows: number;
  imported_rows: number;
  failed_rows: number;
  trial_balance_diff: number | null;
}

export async function analyzeImportHeaders(payload: {
  entity_type: ImportEntityType;
  headers: string[];
  sample_rows: Record<string, unknown>[];
}): Promise<ImportHeaderAnalysis> {
  return fetchApi<ImportHeaderAnalysis>("/api/imports/analyze-headers", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function createImportJob(payload: {
  entity_type: ImportEntityType;
  filename: string;
  file_sha256: string;
  column_mapping: Record<string, string>;
  total_rows: number;
  source_system?: string;
  allow_duplicate?: boolean;
}): Promise<{ job: ImportJobRecord }> {
  return fetchApi<{ job: ImportJobRecord }>("/api/imports/jobs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function validateImportBatch(
  jobId: string,
  rows: { row_index: number; raw: Record<string, unknown> }[]
): Promise<{
  job_id: string;
  batch_valid: number;
  batch_invalid: number;
  total_valid: number;
  total_invalid: number;
  trial_balance_diff: number | null;
  results: { row_index: number; status: string; error?: string | null }[];
}> {
  return fetchApi(`/api/imports/jobs/${encodeURIComponent(jobId)}/batches/validate`, {
    method: "POST",
    body: JSON.stringify({ rows }),
  });
}

export async function commitImportBatch(
  jobId: string,
  rowIndices?: number[]
): Promise<{
  job_id: string;
  status: string;
  committed: number;
  failed: number;
  imported_rows: number;
  failed_rows: number;
  results: { row_index: number; status: string; record_id?: string; error?: string }[];
}> {
  return fetchApi(`/api/imports/jobs/${encodeURIComponent(jobId)}/batches/commit`, {
    method: "POST",
    body: JSON.stringify(rowIndices ? { row_indices: rowIndices } : {}),
  });
}

export async function getImportJob(jobId: string): Promise<{
  job: ImportJobRecord;
  failed_sample: {
    row_index: number;
    status: string;
    error_code?: string | null;
    error_message?: string | null;
    payload?: Record<string, unknown>;
  }[];
}> {
  return fetchApi(`/api/imports/jobs/${encodeURIComponent(jobId)}`);
}

export async function retryFailedImportRows(jobId: string): Promise<{
  job_id: string;
  committed: number;
  failed: number;
}> {
  return fetchApi(`/api/imports/jobs/${encodeURIComponent(jobId)}/retry-failed`, {
    method: "POST",
  });
}

/* ---- Bank Statement Import & Auto-Reconciliation ---- */

export interface BankStatementLineResult {
  id: string;
  line_number: number;
  transaction_date: string;
  description: string | null;
  reference: string | null;
  direction: "IN" | "OUT";
  amount: number;
  is_matched: boolean;
  matched_transaction_id: string | null;
}

export async function importBankStatement(
  bankAccountId: string,
  payload: {
    file_name: string;
    lines: Record<string, unknown>[];
  }
): Promise<{
  import_id: string;
  total_lines: number;
  matched_count: number;
  unmatched_count: number;
  lines: BankStatementLineResult[];
}> {
  return fetchApi(`/api/banking/accounts/${encodeURIComponent(bankAccountId)}/reconcile-import`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function postBankStatementLine(
  lineId: string,
  payload: { counter_account_id: string; description?: string }
): Promise<{ ok?: boolean; already_reconciled?: boolean; journal_entry_id?: string }> {
  return fetchApi(`/api/banking/statement-lines/${encodeURIComponent(lineId)}/post`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/* ---- Retail POS Cashier, Terminals & Z-Report ---- */

export interface PosTerminal {
  id: string;
  terminal_name: string;
  terminal_code: string;
  fbr_pos_id?: string | null;
  warehouse_id?: string | null;
  api_key_last4: string;
  is_active: boolean;
  last_used_at?: string | null;
}

export interface PosSaleRecord {
  id: string;
  receipt_number: string;
  external_receipt_id: string;
  sale_date: string;
  payment_method: "CASH" | "CARD" | "SPLIT" | "MOBILE";
  subtotal: number;
  tax_total: number;
  discount_total: number;
  total: number;
  journal_entry_id?: string | null;
  warehouse_id?: string | null;
  fbr_invoice_number?: string | null;
  fbr_qr_payload?: string | null;
  fbr_status?: string | null;
  items: { name: string; quantity: number; unit_price: number; tax_amount: number; line_total: number }[];
}

export async function listPosTerminals(): Promise<{ items: PosTerminal[] }> {
  return fetchApi<{ items: PosTerminal[] }>("/api/pos/terminals");
}

export async function createPosTerminal(payload: {
  terminal_name: string;
  terminal_code: string;
  fbr_pos_id?: string;
  warehouse_id?: string;
}): Promise<{ terminal: PosTerminal; api_key: string }> {
  return fetchApi("/api/pos/terminals", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function posCheckout(payload: {
  external_receipt_id?: string;
  payment_method: "CASH" | "CARD" | "SPLIT" | "MOBILE";
  sale_date?: string;
  warehouse_id?: string;
  fiscalize?: boolean;
  items: {
    product_id?: string | null;
    name: string;
    quantity: number;
    unit_price: number;
    discount_amount?: number;
    tax_amount?: number;
  }[];
}): Promise<{ already_recorded: boolean; sale: PosSaleRecord }> {
  return fetchApi("/api/pos/checkout", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getPosZReport(saleDate?: string): Promise<{
  sale_date: string;
  receipt_count: number;
  net_sales: number;
  tax_total: number;
  total_collected: number;
  by_payment_method: Record<string, { count: number; total: number }>;
  recent_sales: PosSaleRecord[];
}> {
  const qs = saleDate ? `?sale_date=${encodeURIComponent(saleDate)}` : "";
  return fetchApi(`/api/pos/z-report${qs}`);
}

/* ---- Tier 2: Warehouses, Stock Transfers, Recurring & Demo Showcase ---- */

export interface WarehouseRecord {
  id: string;
  code: string;
  name: string;
  address?: string | null;
  is_default: boolean;
  is_active: boolean;
}

export interface WarehouseStockRow {
  id: string;
  warehouse_id: string;
  product_id: string;
  quantity_on_hand: number;
}

export interface StockTransferRecord {
  id: string;
  transfer_number: string;
  from_warehouse_id: string;
  to_warehouse_id: string;
  transfer_date: string;
  notes?: string | null;
  status: string;
  lines: { id: string; product_id: string; quantity: number }[];
}

export async function listWarehouses(): Promise<{ warehouses: WarehouseRecord[] }> {
  return fetchApi("/api/warehouses");
}

export async function createWarehouse(payload: {
  code: string;
  name: string;
  address?: string;
  is_default?: boolean;
}): Promise<WarehouseRecord> {
  return fetchApi("/api/warehouses", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function listWarehouseStock(warehouseId?: string): Promise<{ stock: WarehouseStockRow[] }> {
  const qs = warehouseId ? `?warehouse_id=${encodeURIComponent(warehouseId)}` : "";
  return fetchApi(`/api/warehouses/stock${qs}`);
}

export async function listStockTransfers(): Promise<{ transfers: StockTransferRecord[] }> {
  return fetchApi("/api/warehouses/transfers");
}

export async function createStockTransfer(payload: {
  from_warehouse_id: string;
  to_warehouse_id: string;
  lines: { product_id: string; quantity: number }[];
  transfer_date?: string;
  notes?: string;
}): Promise<StockTransferRecord> {
  return fetchApi("/api/warehouses/transfers", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface RecurringTemplateRecord {
  id: string;
  name: string;
  frequency: string;
  start_date: string;
  next_due_date: string;
  status: string;
  auto_post: boolean;
  journal_template: {
    description?: string;
    lines: { account_code?: string; account_name?: string; debit: number; credit: number }[];
  };
}

export async function listRecurringTemplates(status?: string): Promise<{ templates: RecurringTemplateRecord[] }> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  return fetchApi(`/api/recurring/templates${qs}`);
}

export async function createRecurringTemplate(payload: {
  name: string;
  frequency: string;
  start_date: string;
  auto_post?: boolean;
  journal_template: {
    description?: string;
    lines: { account_code: string; debit: number; credit: number }[];
  };
}): Promise<RecurringTemplateRecord> {
  return fetchApi("/api/recurring/templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function runDueRecurring(): Promise<{
  generated?: unknown[];
  executed?: unknown[];
  skipped?: unknown[];
  failed?: unknown[];
}> {
  return fetchApi("/api/recurring/run-due", { method: "POST" });
}

export async function updateRecurringStatus(templateId: string, status: string): Promise<RecurringTemplateRecord> {
  return fetchApi(`/api/recurring/templates/${encodeURIComponent(templateId)}/status`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}

export async function seedDemoShowcase(): Promise<{ seeded: string[]; skipped: string[] }> {
  return fetchApi("/api/demo/seed-showcase", { method: "POST" });
}

