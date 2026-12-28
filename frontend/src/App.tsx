import { useCallback, useEffect, useState } from "react";
import { ExternalLink, ShieldCheck } from "lucide-react";
import {
  apiRequest,
  genIdemKey,
  type ChatResponse,
  type HealthResponse,
  type LedgerEntry,
  type LedgerResponse,
  type PortfolioResponse,
  type SipRecord,
  type TraceLogItem,
} from "./api/client";
import { ChatPanel, type ChatBubble } from "./components/ChatPanel";
import { ExecutionWorkspace } from "./components/ExecutionWorkspace";
import { GoldVisuals } from "./components/GoldVisuals";
import { LedgerAndTrace } from "./components/LedgerAndTrace";
import { PortfolioMetrics } from "./components/PortfolioMetrics";

export function App() {
  const [userInput, setUserInput] = useState("manesh-demo");
  const [activeUser, setActiveUser] = useState("manesh-demo");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioResponse | null>(null);
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [sips, setSips] = useState<SipRecord[]>([]);
  const [traces, setTraces] = useState<TraceLogItem[]>([]);
  const [messages, setMessages] = useState<ChatBubble[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [awaitingConfirm, setAwaitingConfirm] = useState(false);
  const [buyAmount, setBuyAmount] = useState("500.00");
  const [busy, setBusy] = useState(false);

  const [buyStatus, setBuyStatus] = useState<{ tone: "neutral" | "ok" | "err"; text: string }>({
    tone: "neutral",
    text: "Ready for Decimal purchase execution.",
  });
  const [sipStatus, setSipStatus] = useState<{ tone: "neutral" | "ok" | "err"; text: string }>({
    tone: "neutral",
    text: "Configure a daily, weekly, or monthly (31st clamped) SIP.",
  });
  const [execStatus, setExecStatus] = useState<{ tone: "neutral" | "ok" | "err"; text: string }>({
    tone: "neutral",
    text: "Ready to process due SIP instalments.",
  });

  const pushTrace = useCallback((item: TraceLogItem) => {
    setTraces((prev) => [item, ...prev].slice(0, 30));
  }, []);

  const refreshUserState = useCallback(
    async (uid: string) => {
      const encoded = encodeURIComponent(uid);
      const [portRes, ledRes, sipsRes] = await Promise.all([
        apiRequest<PortfolioResponse>("GET", `/users/${encoded}/portfolio`),
        apiRequest<LedgerResponse>("GET", `/users/${encoded}/ledger`),
        apiRequest<{ sips: SipRecord[] }>("GET", `/users/${encoded}/sips`),
      ]);
      setTraces((prev) =>
        [portRes.traceItem, ledRes.traceItem, sipsRes.traceItem, ...prev].slice(0, 30),
      );
      if (portRes.ok) setPortfolio(portRes.data);
      if (ledRes.ok) setEntries(ledRes.data.entries || []);
      if (sipsRes.ok) setSips(sipsRes.data.sips || []);
    },
    [],
  );

  const loadOrCreateUser = useCallback(
    async (uidRaw: string) => {
      const clean = uidRaw.trim() || "manesh-demo";
      setBusy(true);
      try {
        const res = await apiRequest("POST", "/users", {
          user_id: clean,
          display_name: clean,
        });
        pushTrace(res.traceItem);
        if (res.ok) {
          setActiveUser(clean);
          setConversationId(null);
          setAwaitingConfirm(false);
          setMessages([]);
          await refreshUserState(clean);
        }
      } finally {
        setBusy(false);
      }
    },
    [pushTrace, refreshUserState],
  );

  useEffect(() => {
    void (async () => {
      const h = await apiRequest<HealthResponse>("GET", "/health");
      pushTrace(h.traceItem);
      if (h.ok) setHealth(h.data);
      await loadOrCreateUser("manesh-demo");
    })();
  }, [loadOrCreateUser, pushTrace]);

  const handleChatSend = async (text: string, isConfirm = false) => {
    setBusy(true);
    setMessages((prev) => [...prev, { id: genIdemKey("u"), role: "user", text }]);
    try {
      const payload: Record<string, unknown> = {
        user_id: activeUser,
        message: text,
        conversation_id: conversationId,
      };
      if (isConfirm) payload.idempotency_key = genIdemKey("chat-confirm");
      const res = await apiRequest<ChatResponse>("POST", "/chat", payload);
      pushTrace(res.traceItem);
      if (res.ok) {
        setConversationId(res.data.conversation_id);
        setAwaitingConfirm(res.data.next_step === "awaiting_confirmation");
        setMessages((prev) => [
          ...prev,
          {
            id: genIdemKey("a"),
            role: "assistant",
            text: res.data.response_text,
            intent: res.data.intent,
            actionTaken: res.data.action_taken,
            traceId: res.data.trace_id,
          },
        ]);
        if (res.data.execution_result) {
          await refreshUserState(activeUser);
        }
      } else {
        setMessages((prev) => [
          ...prev,
          {
            id: genIdemKey("e"),
            role: "assistant",
            text: res.data.detail || "Request failed.",
            intent: res.data.code || "error",
            traceId: res.data.trace_id,
          },
        ]);
      }
    } finally {
      setBusy(false);
    }
  };

  const handlePurchase = async (amountInr: string, key: string) => {
    setBusy(true);
    try {
      const res = await apiRequest<{
        purchase_id: string;
        amount_inr: string;
        gold_quantity_grams: string;
        replayed: boolean;
        trace_id: string;
      }>("POST", "/purchases", { user_id: activeUser, amount_inr: amountInr.trim() }, {
        "Idempotency-Key": key.trim(),
      });
      pushTrace(res.traceItem);
      if (res.ok) {
        const tag = res.data.replayed ? "[REPLAYED SAME ID]" : "[CREATED]";
        setBuyStatus({
          tone: "ok",
          text: `${tag} ${res.data.purchase_id}: Rs ${res.data.amount_inr} -> ${res.data.gold_quantity_grams} g (trace: ${res.data.trace_id})`,
        });
        await refreshUserState(activeUser);
      } else {
        setBuyStatus({
          tone: "err",
          text: `[HTTP ${res.status} ${res.data.code}] ${res.data.detail}`,
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const handleCreateSip = async (payload: {
    amount_inr: string;
    frequency: "daily" | "weekly" | "monthly";
    start_date: string;
    day_of_month: number | null;
  }) => {
    setBusy(true);
    try {
      const res = await apiRequest<{ sip_id: string; schedule_summary: string }>(
        "POST",
        "/sips",
        { user_id: activeUser, ...payload },
        { "Idempotency-Key": genIdemKey("sip") },
      );
      pushTrace(res.traceItem);
      if (res.ok) {
        setSipStatus({
          tone: "ok",
          text: `Created ${res.data.sip_id}: ${res.data.schedule_summary}`,
        });
        await refreshUserState(activeUser);
      } else {
        setSipStatus({
          tone: "err",
          text: `[HTTP ${res.status} ${res.data.code}] ${res.data.detail}`,
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSipTransition = async (
    sipId: string,
    action: "pause" | "resume" | "cancel",
    asOfDate: string,
  ) => {
    setBusy(true);
    try {
      const body = action === "resume" ? { as_of_date: asOfDate } : undefined;
      const res = await apiRequest<{ status: string; next_due_date: string }>(
        "POST",
        `/sips/${sipId}/${action}`,
        body,
        { "Idempotency-Key": genIdemKey(`sip-${action}`) },
      );
      pushTrace(res.traceItem);
      if (res.ok) {
        setSipStatus({
          tone: "ok",
          text: `SIP ${sipId} -> ${res.data.status} (next due: ${res.data.next_due_date})`,
        });
        await refreshUserState(activeUser);
      } else {
        setSipStatus({
          tone: "err",
          text: `[HTTP ${res.status} ${res.data.code}] ${res.data.detail}`,
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const handleExecuteDue = async (asOfDate: string) => {
    setBusy(true);
    try {
      const res = await apiRequest<{
        as_of_date: string;
        executed_count: number;
        skipped_sips: unknown[];
        failures: unknown[];
        trace_id: string;
      }>("POST", "/sips/execute-due", { as_of_date: asOfDate, user_id: activeUser });
      pushTrace(res.traceItem);
      if (res.ok) {
        setExecStatus({
          tone: "ok",
          text: `As of ${res.data.as_of_date}: executed=${res.data.executed_count}, skipped=${res.data.skipped_sips.length}, failures=${res.data.failures.length} (trace: ${res.data.trace_id})`,
        });
        await refreshUserState(activeUser);
      } else {
        setExecStatus({
          tone: "err",
          text: `[HTTP ${res.status}] ${res.data.detail}`,
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const buyRateNum = portfolio?.indicative_buy_rate_inr
    ? Number(portfolio.indicative_buy_rate_inr)
    : 7500;

  return (
    <>
      <header className="topbar">
        <div className="brand-group">
          <div className="brand-mark">Au</div>
          <div>
            <h1 className="brand-title">Kuber.AI 24K Digital Gold &amp; SIP Ledger</h1>
            <span className="brand-sub">
              Decimal-exact bullion accounting · Idempotent execution
            </span>
          </div>
          <span
            id="healthPill"
            className={`pill ${health?.db === "ok" ? "pill-emerald" : "pill-rose"}`}
          >
            <ShieldCheck size={12} />
            {health ? `DB: ${health.db.toUpperCase()}` : "Checking /health..."}
          </span>
          <span id="modePill" className="pill pill-gold">
            Mode: {health?.price_provider_mode ?? "--"}
          </span>
        </div>

        <div className="user-controls">
          <label htmlFor="userIdInput" style={{ fontSize: 12, color: "var(--ink-muted)" }}>
            Account
          </label>
          <input
            id="userIdInput"
            value={userInput}
            onChange={(e) => setUserInput(e.target.value)}
            style={{ width: 145 }}
          />
          <button
            id="switchUserBtn"
            type="button"
            className="btn-sm"
            disabled={busy}
            onClick={() => void loadOrCreateUser(userInput)}
          >
            Load / Create User
          </button>
          <a
            href="/docs"
            target="_blank"
            rel="noreferrer"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
              fontSize: 12,
              fontWeight: 600,
              color: "var(--navy)",
              textDecoration: "none",
            }}
          >
            OpenAPI <ExternalLink size={12} />
          </a>
        </div>
      </header>

      <main className="page-shell">
        <PortfolioMetrics portfolio={portfolio} />

        <GoldVisuals entries={entries} previewAmount={buyAmount} buyRate={buyRateNum} />

        <section className="workspace-grid">
          <ChatPanel
            userId={activeUser}
            messages={messages}
            awaitingConfirm={awaitingConfirm}
            busy={busy}
            onSend={handleChatSend}
          />
          <ExecutionWorkspace
            buyAmount={buyAmount}
            onBuyAmountChange={setBuyAmount}
            buyRate={buyRateNum}
            buyStatus={buyStatus}
            sipStatus={sipStatus}
            execStatus={execStatus}
            sips={sips}
            busy={busy}
            onPurchase={handlePurchase}
            onCreateSip={handleCreateSip}
            onSipTransition={handleSipTransition}
            onExecuteDue={handleExecuteDue}
          />
        </section>

        <LedgerAndTrace
          entries={entries}
          traces={traces}
          onRefresh={() => refreshUserState(activeUser)}
        />
      </main>
    </>
  );
}
