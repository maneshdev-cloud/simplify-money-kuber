import { Activity, BookOpenCheck, RefreshCw } from "lucide-react";
import type { LedgerEntry, TraceLogItem } from "../api/client";

interface Props {
  entries: LedgerEntry[];
  traces: TraceLogItem[];
  onRefresh: () => Promise<void>;
}

export function LedgerAndTrace({ entries, traces, onRefresh }: Props) {
  return (
    <>
      <section className="card" style={{ marginBottom: 18 }}>
        <div className="card-header">
          <span className="card-title-row">
            <BookOpenCheck size={15} color="#047857" />
            <span>Append-Only Ledger (Chronological, SQLite Trigger Protected)</span>
          </span>
          <button
            id="refreshBtn"
            type="button"
            className="btn-sm"
            onClick={() => void onRefresh()}
          >
            <RefreshCw size={12} /> Refresh All
          </button>
        </div>

        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Type</th>
                <th>Status</th>
                <th>Amount (INR)</th>
                <th>Gold (g)</th>
                <th>Rate (INR/g)</th>
                <th>Masked Key</th>
                <th>Trace ID</th>
                <th>Timestamp (UTC)</th>
              </tr>
            </thead>
            <tbody id="ledgerBody">
              {entries.length === 0 ? (
                <tr>
                  <td colSpan={8} style={{ color: "var(--ink-muted)", textAlign: "center" }}>
                    No ledger entries yet.
                  </td>
                </tr>
              ) : (
                entries.map((e) => (
                  <tr key={e.ledger_id}>
                    <td>
                      <span
                        className={`pill ${e.entry_type === "sip_instalment" ? "pill-gold" : "pill-navy"}`}
                      >
                        {e.entry_type}
                      </span>
                    </td>
                    <td>
                      <span className="pill pill-emerald">{e.status}</span>
                    </td>
                    <td className="num" style={{ fontWeight: 600 }}>
                      Rs {e.amount_inr}
                    </td>
                    <td className="num" style={{ color: "var(--gold-dark)", fontWeight: 600 }}>
                      {e.gold_quantity_grams}
                    </td>
                    <td className="num">Rs {e.price_per_gram_inr}</td>
                    <td className="num">{e.idempotency_key_masked || "--"}</td>
                    <td className="num" style={{ color: "var(--ink-secondary)" }}>
                      {e.trace_id}
                    </td>
                    <td className="num">{e.created_at}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <span className="card-title-row">
            <Activity size={15} color="#1e293b" />
            <span>Live API Trace Inspector (trace_id Correlation)</span>
          </span>
          <span className="pill pill-navy">Synced With JSON Server Logs</span>
        </div>
        <div id="traceList" className="trace-drawer">
          {traces.map((t) => {
            const stCls =
              t.status >= 500
                ? "pill-rose"
                : t.status >= 400
                  ? "pill-gold"
                  : "pill-emerald";
            return (
              <div key={t.id} className="trace-row num">
                <span>
                  <strong>{t.method}</strong> {t.path} &rarr;{" "}
                  <span className={`pill ${stCls}`}>{t.status}</span> ({t.note}) · {t.durationMs}ms
                </span>
                <span style={{ color: "var(--gold-dark)", fontWeight: 600 }}>{t.traceId}</span>
              </div>
            );
          })}
        </div>
      </section>
    </>
  );
}
