export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  db: string;
  price_provider_mode: string;
  trace_id: string;
}

export interface PortfolioResponse {
  user_id: string;
  display_name: string;
  total_invested_inr: string;
  total_gold_grams: string;
  weighted_avg_buy_price_inr: string;
  executed_entries_count: number;
  active_sips_count: number;
  paused_sips_count: number;
  cancelled_sips_count: number;
  indicative_buy_rate_inr: string | null;
  indicative_sell_rate_inr: string | null;
  indicative_sell_value_inr: string | null;
  price_source: string | null;
  cost_transparency_note: string;
  trace_id: string;
}

export interface LedgerEntry {
  ledger_id: string;
  entry_type: "purchase" | "sip_instalment";
  source_id: string;
  amount_inr: string;
  gold_quantity_grams: string;
  price_per_gram_inr: string;
  status: string;
  idempotency_key_masked: string | null;
  trace_id: string;
  created_at: string;
}

export interface LedgerResponse {
  user_id: string;
  display_name: string;
  entries: LedgerEntry[];
  summary: {
    entry_count: number;
    total_invested_inr: string;
    total_gold_grams: string;
  };
  trace_id: string;
}

export interface SipRecord {
  sip_id: string;
  user_id: string;
  amount_inr: string;
  frequency: "daily" | "weekly" | "monthly";
  start_date: string;
  day_of_month: number | null;
  next_due_date: string;
  end_date: string | null;
  instalment_count: number | null;
  executed_instalments_count: number;
  status: "active" | "paused" | "cancelled" | "completed";
  trace_id: string;
  created_at: string;
  updated_at: string;
}

export interface ChatResponse {
  conversation_id: string;
  intent: string;
  language: string;
  response_text: string;
  action_taken: string;
  next_step: string;
  extracted_entities: Record<string, unknown>;
  execution_result: Record<string, unknown> | null;
  replayed: boolean;
  trace_id: string;
}

export interface TraceLogItem {
  id: string;
  method: string;
  path: string;
  status: number;
  traceId: string;
  note: string;
  durationMs: number;
}

export interface ApiResult<T> {
  ok: boolean;
  status: number;
  data: T & { code?: string; detail?: string; trace_id?: string };
  traceItem: TraceLogItem;
}

export function genIdemKey(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

export async function apiRequest<T>(
  method: string,
  path: string,
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<ApiResult<T>> {
  const started = performance.now();
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", ...headers },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const data = (await res.json()) as T & {
    code?: string;
    detail?: string;
    trace_id?: string;
    intent?: string;
    status?: string;
  };
  const durationMs = Math.round((performance.now() - started) * 10) / 10;
  const traceId = data.trace_id || res.headers.get("X-Trace-Id") || "--";
  const note = String(data.code || data.intent || data.status || "ok");

  return {
    ok: res.ok,
    status: res.status,
    data,
    traceItem: {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      method,
      path,
      status: res.status,
      traceId,
      note,
      durationMs,
    },
  };
}
