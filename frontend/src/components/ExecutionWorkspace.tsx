import { useMemo, useState } from "react";
import { Calendar, KeyRound, Play, RefreshCw, ShoppingBag } from "lucide-react";
import { genIdemKey, type SipRecord } from "../api/client";

interface Props {
  buyAmount: string;
  onBuyAmountChange: (val: string) => void;
  buyRate: number;
  buyStatus: { tone: "neutral" | "ok" | "err"; text: string };
  sipStatus: { tone: "neutral" | "ok" | "err"; text: string };
  execStatus: { tone: "neutral" | "ok" | "err"; text: string };
  sips: SipRecord[];
  busy: boolean;
  onPurchase: (amountInr: string, idempotencyKey: string, isReplay: boolean) => Promise<void>;
  onCreateSip: (payload: {
    amount_inr: string;
    frequency: "daily" | "weekly" | "monthly";
    start_date: string;
    day_of_month: number | null;
  }) => Promise<void>;
  onSipTransition: (sipId: string, action: "pause" | "resume" | "cancel", asOfDate: string) => Promise<void>;
  onExecuteDue: (asOfDate: string) => Promise<void>;
}

function clampMonthDay(year: number, monthIndex0: number, anchorDay: number): Date {
  const lastDay = new Date(Date.UTC(year, monthIndex0 + 1, 0)).getUTCDate();
  return new Date(Date.UTC(year, monthIndex0, Math.min(anchorDay, lastDay)));
}

function projectNextDates(
  frequency: "daily" | "weekly" | "monthly",
  startDate: string,
  dayOfMonthStr: string,
): Array<{ iso: string; note: string; kind: "normal" | "clamped" | "catchup" }> {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(startDate)) return [];
  const [y, m, d] = startDate.split("-").map(Number);
  const start = new Date(Date.UTC(y, m - 1, d));
  if (Number.isNaN(start.getTime())) return [];

  const todayIso = new Date().toISOString().slice(0, 10);
  const anchor = dayOfMonthStr.trim() ? Number(dayOfMonthStr) : d;
  const out: Array<{ iso: string; note: string; kind: "normal" | "clamped" | "catchup" }> = [];

  let cur =
    frequency === "monthly" && anchor >= 1 && anchor <= 31
      ? clampMonthDay(y, m - 1, anchor)
      : start;
  if (frequency === "monthly" && cur < start) {
    cur = clampMonthDay(y, m, anchor);
  }

  for (let i = 0; i < 4; i++) {
    const iso = cur.toISOString().slice(0, 10);
    const isClamped = frequency === "monthly" && anchor > cur.getUTCDate();
    const isCatchup = iso < todayIso;
    out.push({
      iso,
      note: isClamped ? `Clamped (ref ${anchor})` : isCatchup ? "Catch-up due" : "Scheduled",
      kind: isClamped ? "clamped" : isCatchup ? "catchup" : "normal",
    });

    if (frequency === "daily") {
      cur = new Date(cur.getTime() + 86400000);
    } else if (frequency === "weekly") {
      cur = new Date(cur.getTime() + 7 * 86400000);
    } else {
      cur = clampMonthDay(cur.getUTCFullYear(), cur.getUTCMonth() + 1, Math.min(31, Math.max(1, anchor)));
    }
  }
  return out;
}

export function ExecutionWorkspace({
  buyAmount,
  onBuyAmountChange,
  buyRate,
  buyStatus,
  sipStatus,
  execStatus,
  sips,
  busy,
  onPurchase,
  onCreateSip,
  onSipTransition,
  onExecuteDue,
}: Props) {
  const todayIso = new Date().toISOString().slice(0, 10);
  const [tab, setTab] = useState<"buy" | "sip" | "exec">("buy");
  const [buyKey, setBuyKey] = useState(() => genIdemKey("buy"));
  const [sipAmount, setSipAmount] = useState("100.00");
  const [sipFreq, setSipFreq] = useState<"daily" | "weekly" | "monthly">("daily");
  const [sipStart, setSipStart] = useState(todayIso);
  const [sipDom, setSipDom] = useState("");
  const [asOfDate, setAsOfDate] = useState(todayIso);

  const estGrams = useMemo(() => {
    const n = Number(buyAmount);
    if (!Number.isFinite(n) || n <= 0 || buyRate <= 0) return "Enter valid INR";
    return `${(n / buyRate).toFixed(4)} g @ Rs ${buyRate.toFixed(2)}/g`;
  }, [buyAmount, buyRate]);

  const projectedDates = useMemo(
    () => projectNextDates(sipFreq, sipStart, sipDom),
    [sipFreq, sipStart, sipDom],
  );

  const statusCls = (tone: "neutral" | "ok" | "err") =>
    tone === "ok" ? "callout ok" : tone === "err" ? "callout err" : "callout";

  return (
    <div className="card">
      <div className="tab-strip">
        <button
          type="button"
          className={`tab-btn ${tab === "buy" ? "active" : ""}`}
          onClick={() => setTab("buy")}
        >
          <ShoppingBag size={13} /> One-Time Buy
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "sip" ? "active" : ""}`}
          onClick={() => setTab("sip")}
        >
          <Calendar size={13} /> SIP Manager
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "exec" ? "active" : ""}`}
          onClick={() => setTab("exec")}
        >
          <Play size={13} /> Run Scheduler
        </button>
      </div>

      <div className="card-body">
        {tab === "buy" && (
          <div id="tab-buy">
            <div className="field-grid">
              <div className="field">
                <label htmlFor="buyAmount">Amount (INR plain decimal string)</label>
                <input
                  id="buyAmount"
                  value={buyAmount}
                  onChange={(e) => onBuyAmountChange(e.target.value)}
                />
              </div>
              <div className="field">
                <label>Estimated Gold Credit (ROUND_HALF_UP)</label>
                <div id="buyPreview" className="callout num" style={{ marginTop: 0 }}>
                  {estGrams}
                </div>
              </div>
            </div>

            <div className="field" style={{ marginBottom: 12 }}>
              <label htmlFor="buyKey">Idempotency-Key (Required Header)</label>
              <div style={{ display: "flex", gap: 6 }}>
                <input
                  id="buyKey"
                  value={buyKey}
                  onChange={(e) => setBuyKey(e.target.value)}
                />
                <button
                  id="regenKeyBtn"
                  type="button"
                  className="btn-sm"
                  style={{ whiteSpace: "nowrap" }}
                  onClick={() => setBuyKey(genIdemKey("buy"))}
                >
                  <KeyRound size={12} /> New Key
                </button>
              </div>
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              <button
                id="buySubmitBtn"
                type="button"
                className="btn-navy"
                disabled={busy}
                onClick={() => {
                  const fresh = genIdemKey("buy");
                  setBuyKey(fresh);
                  void onPurchase(buyAmount, fresh, false);
                }}
              >
                Execute Purchase
              </button>
              <button
                id="buyReplayBtn"
                type="button"
                disabled={busy}
                onClick={() => void onPurchase(buyAmount, buyKey, true)}
              >
                <RefreshCw size={13} /> Replay Same Key (Prove No Double Charge)
              </button>
            </div>
            <div id="buyStatus" className={statusCls(buyStatus.tone)}>
              {buyStatus.text}
            </div>
          </div>
        )}

        {tab === "sip" && (
          <div id="tab-sip">
            <div className="field-grid">
              <div className="field">
                <label htmlFor="sipAmount">SIP Amount (INR)</label>
                <input
                  id="sipAmount"
                  value={sipAmount}
                  onChange={(e) => setSipAmount(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="sipFreq">Frequency</label>
                <select
                  id="sipFreq"
                  value={sipFreq}
                  onChange={(e) => setSipFreq(e.target.value as "daily" | "weekly" | "monthly")}
                >
                  <option value="daily">daily</option>
                  <option value="weekly">weekly</option>
                  <option value="monthly">monthly</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="sipStart">Start Date (YYYY-MM-DD)</label>
                <input
                  id="sipStart"
                  type="date"
                  value={sipStart}
                  onChange={(e) => setSipStart(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="sipDom">Day of Month (monthly, e.g. 31)</label>
                <input
                  id="sipDom"
                  type="number"
                  min={1}
                  max={31}
                  value={sipDom}
                  onChange={(e) => setSipDom(e.target.value)}
                  placeholder="Optional (1-31)"
                />
              </div>
            </div>

            {projectedDates.length > 0 && (
              <div>
                <div style={{ fontSize: 11, fontWeight: 600, color: "var(--ink-muted)" }}>
                  Projected Next 4 Instalment Dates:
                </div>
                <div className="schedule-strip">
                  {projectedDates.map((d) => (
                    <div
                      key={d.iso}
                      className={`sched-node ${d.kind === "clamped" ? "clamped" : d.kind === "catchup" ? "catchup" : ""}`}
                    >
                      <div className="num" style={{ fontWeight: 600 }}>
                        {d.iso}
                      </div>
                      <div style={{ fontSize: 10 }}>{d.note}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <button
              id="createSipBtn"
              type="button"
              className="btn-gold"
              disabled={busy}
              onClick={() =>
                void onCreateSip({
                  amount_inr: sipAmount,
                  frequency: sipFreq,
                  start_date: sipStart,
                  day_of_month: sipDom.trim() ? Number(sipDom) : null,
                })
              }
            >
              Create SIP Schedule
            </button>
            <div id="sipStatus" className={statusCls(sipStatus.tone)}>
              {sipStatus.text}
            </div>

            <div id="sipList" className="sip-list">
              {sips.map((s) => {
                const pillCls =
                  s.status === "active"
                    ? "pill-emerald"
                    : s.status === "paused"
                      ? "pill-gold"
                      : s.status === "cancelled"
                        ? "pill-rose"
                        : "pill-navy";
                return (
                  <div key={s.sip_id} className="sip-card">
                    <div>
                      <div>
                        <strong>
                          {s.frequency.toUpperCase()} Rs {s.amount_inr}
                        </strong>{" "}
                        <span className={`pill ${pillCls}`}>{s.status}</span>
                      </div>
                      <div style={{ fontSize: 11, color: "var(--ink-muted)" }} className="num">
                        ID: {s.sip_id} | Next due: {s.next_due_date} | Executed:{" "}
                        {s.executed_instalments_count}
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 5 }}>
                      {s.status === "active" && (
                        <button
                          type="button"
                          className="btn-sm"
                          disabled={busy}
                          onClick={() => void onSipTransition(s.sip_id, "pause", asOfDate)}
                        >
                          Pause
                        </button>
                      )}
                      {s.status === "paused" && (
                        <button
                          type="button"
                          className="btn-sm btn-emerald"
                          disabled={busy}
                          onClick={() => void onSipTransition(s.sip_id, "resume", asOfDate)}
                        >
                          Resume
                        </button>
                      )}
                      {s.status !== "cancelled" && s.status !== "completed" && (
                        <button
                          type="button"
                          className="btn-sm btn-danger"
                          disabled={busy}
                          onClick={() => void onSipTransition(s.sip_id, "cancel", asOfDate)}
                        >
                          Cancel
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {tab === "exec" && (
          <div id="tab-exec">
            <div className="callout" style={{ marginTop: 0, marginBottom: 12 }}>
              Simulates calendar due runs without waiting real days. Guarded by database unique
              constraint <code>(sip_id, scheduled_date)</code>.
            </div>
            <div className="field" style={{ marginBottom: 12 }}>
              <label htmlFor="asOfDate">Execute Due Up To (as_of_date)</label>
              <input
                id="asOfDate"
                type="date"
                value={asOfDate}
                onChange={(e) => setAsOfDate(e.target.value)}
              />
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              <button
                id="execDueBtn"
                type="button"
                className="btn-navy"
                disabled={busy}
                onClick={() => void onExecuteDue(asOfDate)}
              >
                Run POST /sips/execute-due
              </button>
              <button
                id="execRepeatBtn"
                type="button"
                disabled={busy}
                onClick={() => void onExecuteDue(asOfDate)}
              >
                <RefreshCw size={13} /> Run Again (Prove Idempotent)
              </button>
            </div>
            <div id="execStatus" className={statusCls(execStatus.tone)}>
              {execStatus.text}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
