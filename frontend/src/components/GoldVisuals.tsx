import { useState } from "react";
import { BarChart3, Info } from "lucide-react";
import type { LedgerEntry } from "../api/client";

interface VisualProps {
  entries: LedgerEntry[];
  previewAmount: string;
  buyRate: number;
}

export function GoldVisuals({ entries, previewAmount, buyRate }: VisualProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  // Build chronological cumulative series in exact arithmetic scaled to cents/ten-thousandths
  let cumInr = 0;
  let cumGrams = 0;
  const points = entries.map((e, i) => {
    const amt = Number(e.amount_inr);
    const g = Number(e.gold_quantity_grams);
    cumInr = Math.round((cumInr + amt) * 100) / 100;
    cumGrams = Math.round((cumGrams + g) * 10000) / 10000;
    return {
      idx: i,
      label: `#${i + 1}`,
      type: e.entry_type,
      amt,
      grams: g,
      cumInr,
      cumGrams,
      rate: e.price_per_gram_inr,
      traceId: e.trace_id,
    };
  });

  const maxCumGrams = Math.max(0.05, ...points.map((p) => p.cumGrams));
  const maxStepInr = Math.max(100, ...points.map((p) => p.amt));

  const W = 540;
  const H = 175;
  const PAD_L = 54;
  const PAD_R = 52;
  const PAD_T = 16;
  const PAD_B = 28;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;
  const xInset = 22;

  const xFor = (i: number) =>
    points.length <= 1
      ? PAD_L + plotW / 2
      : PAD_L + xInset + (i / (points.length - 1)) * Math.max(1, plotW - xInset * 2);
  const yGrams = (g: number) => PAD_T + plotH - (g / maxCumGrams) * plotH;
  const barH = (amt: number) => Math.max(6, (amt / maxStepInr) * (plotH * 0.68));

  const linePath = points
    .map((pt, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yGrams(pt.cumGrams).toFixed(1)}`)
    .join(" ");

  const areaPath =
    points.length > 0
      ? `${linePath} L${xFor(points.length - 1).toFixed(1)},${(PAD_T + plotH).toFixed(1)} L${xFor(0).toFixed(1)},${(PAD_T + plotH).toFixed(1)} Z`
      : "";

  const activePoint = hoverIdx !== null ? points[hoverIdx] : points[points.length - 1] ?? null;

  // Live Day-1 GST & Spread transparency calculation
  const parsedAmt = Number(previewAmount);
  const validAmt = Number.isFinite(parsedAmt) && parsedAmt >= 10 && buyRate > 0 ? parsedAmt : 500;
  const netPreGst = validAmt / 1.03;
  const gstAmount = validAmt - netPreGst;
  const spreadLoss = netPreGst * 0.03;
  const day1SellValue = netPreGst - spreadLoss;

  const goldPct = (day1SellValue / validAmt) * 100;
  const gstPct = (gstAmount / validAmt) * 100;
  const spreadPct = (spreadLoss / validAmt) * 100;

  return (
    <section className="visuals-grid" aria-label="Portfolio and cost transparency charts">
      {/* Cumulative Gold & Cash Ledger SVG Chart */}
      <div className="card">
        <div className="card-header">
          <span className="card-title-row">
            <BarChart3 size={15} color="#d97706" />
            <span>Gold Vault Accumulation &amp; Cash Flows</span>
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <span className="pill pill-gold">Cumulative g</span>
            <span className="pill pill-navy">Buy</span>
            <span className="pill pill-emerald">SIP</span>
          </div>
        </div>
        <div className="card-body" style={{ paddingBottom: 12 }}>
          {points.length === 0 ? (
            <div
              style={{
                height: 175,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: "var(--ink-muted)",
                background: "var(--surface-slate)",
                borderRadius: 6,
                border: "1px dashed var(--border-strong)",
              }}
            >
              Execute a purchase or SIP instalment to chart live 24K gold accumulation.
            </div>
          ) : (
            <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }}>
              <defs>
                <linearGradient id="goldFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#f59e0b" stopOpacity="0.26" />
                  <stop offset="100%" stopColor="#f59e0b" stopOpacity="0.02" />
                </linearGradient>
              </defs>

              {[0, 0.5, 1].map((frac) => {
                const y = PAD_T + plotH * (1 - frac);
                return (
                  <g key={frac}>
                    <line
                      x1={PAD_L}
                      y1={y}
                      x2={W - PAD_R}
                      y2={y}
                      stroke="#e5e7eb"
                      strokeDasharray={frac === 0 ? undefined : "3 3"}
                    />
                    <text x={PAD_L - 6} y={y + 3} fontSize="10" fill="#64748b" textAnchor="end">
                      {(maxCumGrams * frac).toFixed(3)}g
                    </text>
                  </g>
                );
              })}

              {areaPath && <path d={areaPath} fill="url(#goldFill)" />}

              {points.map((pt, i) => {
                const cx = xFor(i);
                const h = barH(pt.amt);
                const yTop = PAD_T + plotH - h;
                const fill = pt.type === "sip_instalment" ? "#059669" : "#1e293b";
                return (
                  <g
                    key={pt.idx}
                    onMouseEnter={() => setHoverIdx(i)}
                    onMouseLeave={() => setHoverIdx(null)}
                    style={{ cursor: "pointer" }}
                  >
                    <rect
                      x={cx - 8}
                      y={yTop}
                      width={16}
                      height={h}
                      rx={3}
                      fill={fill}
                      opacity={hoverIdx === i ? 0.95 : 0.72}
                    />
                    <text
                      x={cx}
                      y={H - 8}
                      fontSize="10"
                      fill="#64748b"
                      textAnchor="middle"
                    >
                      {pt.label}
                    </text>
                  </g>
                );
              })}

              {linePath && (
                <path
                  d={linePath}
                  fill="none"
                  stroke="#d97706"
                  strokeWidth={2.5}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}

              {points.map((pt, i) => {
                const cx = xFor(i);
                const cy = yGrams(pt.cumGrams);
                return (
                  <circle
                    key={`dot-${pt.idx}`}
                    cx={cx}
                    cy={cy}
                    r={hoverIdx === i ? 5.5 : 4}
                    fill="#fffbeb"
                    stroke="#b45309"
                    strokeWidth={2}
                  />
                );
              })}
            </svg>
          )}

          {activePoint && (
            <div
              className="callout"
              style={{
                marginTop: 8,
                display: "flex",
                flexWrap: "wrap",
                justifyContent: "space-between",
                gap: 8,
              }}
            >
              <span>
                <strong>Entry {activePoint.label}</strong> ({activePoint.type})
              </span>
              <span className="num">
                +Rs {activePoint.amt.toFixed(2)} | +{activePoint.grams.toFixed(4)} g | Total:{" "}
                <strong>{activePoint.cumGrams.toFixed(4)} g</strong>
              </span>
            </div>
          )}
        </div>
      </div>

      {/* Day-1 Cost Transparency Visualizer */}
      <div className="card">
        <div className="card-header">
          <span className="card-title-row">
            <Info size={15} color="#059669" />
            <span>Day-1 Retail Cost &amp; Spread Breakdown</span>
          </span>
          <span className="pill pill-emerald">Play Store Gap Fix</span>
        </div>
        <div className="card-body">
          <div style={{ fontSize: 12, color: "var(--ink-secondary)" }}>
            For a retail purchase of <strong className="num">Rs {validAmt.toFixed(2)}</strong> at{" "}
            <strong className="num">Rs {buyRate.toFixed(2)}/g</strong>:
          </div>

          <div className="waterfall-bar" aria-label="Cost breakdown bar">
            <div
              className="wf-seg-gold"
              style={{ width: `${goldPct.toFixed(1)}%` }}
              title={`Instant liquidation value ~Rs ${day1SellValue.toFixed(2)}`}
            />
            <div
              className="wf-seg-gst"
              style={{ width: `${gstPct.toFixed(1)}%` }}
              title={`3% GST Rs ${gstAmount.toFixed(2)}`}
            />
            <div
              className="wf-seg-spread"
              style={{ width: `${spreadPct.toFixed(1)}%` }}
              title={`~3% Spread Rs ${spreadLoss.toFixed(2)}`}
            />
          </div>

          <div className="wf-legend">
            <div className="wf-item">
              <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>
                <span className="wf-dot" style={{ background: "var(--gold)" }} />
                Day-1 Sell Value
              </div>
              <div className="num" style={{ fontWeight: 700, fontSize: 14, marginTop: 2 }}>
                Rs {day1SellValue.toFixed(2)}
              </div>
            </div>
            <div className="wf-item">
              <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>
                <span className="wf-dot" style={{ background: "#64748b" }} />
                Govt GST (3%)
              </div>
              <div className="num" style={{ fontWeight: 700, fontSize: 14, marginTop: 2 }}>
                -Rs {gstAmount.toFixed(2)}
              </div>
            </div>
            <div className="wf-item">
              <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>
                <span className="wf-dot" style={{ background: "#e11d48" }} />
                Spread (~3%)
              </div>
              <div className="num" style={{ fontWeight: 700, fontSize: 14, marginTop: 2 }}>
                -Rs {spreadLoss.toFixed(2)}
              </div>
            </div>
          </div>

          <div className="callout" style={{ marginTop: 12 }}>
            <strong>Transparency vs Basic Apps:</strong> Gold ETFs &amp; SGBs avoid the 3% retail GST
            and wide spread. Ledger records exact gross amount (<span className="num">Rs {validAmt.toFixed(2)}</span>
            ) &rarr; <span className="num">{(validAmt / buyRate).toFixed(4)} g</span> cleanly.
          </div>
        </div>
      </div>
    </section>
  );
}
