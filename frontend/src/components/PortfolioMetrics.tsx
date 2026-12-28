import { Coins, IndianRupee, Repeat, ShieldAlert } from "lucide-react";
import type { PortfolioResponse } from "../api/client";

interface Props {
  portfolio: PortfolioResponse | null;
}

export function PortfolioMetrics({ portfolio }: Props) {
  const invested = portfolio?.total_invested_inr ?? "0.00";
  const grams = portfolio?.total_gold_grams ?? "0.0000";
  const avgBuy = portfolio?.weighted_avg_buy_price_inr ?? "0.00";
  const sellVal = portfolio?.indicative_sell_value_inr;
  const activeSips = portfolio?.active_sips_count ?? 0;
  const spotRate = portfolio?.indicative_buy_rate_inr;

  return (
    <section className="metrics-grid" aria-label="Portfolio summary metrics">
      <div className="metric-card accent-navy">
        <div className="metric-head">
          <span>Invested Principal</span>
          <IndianRupee size={15} color="#1e293b" />
        </div>
        <div id="mInvested" className="metric-val num">
          Rs {invested}
        </div>
        <div id="mEntries" className="metric-sub">
          {portfolio?.executed_entries_count ?? 0} immutable ledger entries
        </div>
      </div>

      <div className="metric-card accent-gold">
        <div className="metric-head">
          <span>24K Vault Holdings (4 dp)</span>
          <Coins size={15} color="#d97706" />
        </div>
        <div id="mGrams" className="metric-val num" style={{ color: "var(--gold-dark)" }}>
          {grams} g
        </div>
        <div id="mAvgRate" className="metric-sub num">
          Avg buy: Rs {avgBuy}/g
        </div>
      </div>

      <div className="metric-card accent-rose">
        <div className="metric-head">
          <span>Indicative Instant Sell</span>
          <ShieldAlert size={15} color="#dc2626" />
        </div>
        <div id="mSellValue" className="metric-val num">
          {sellVal ? `Rs ${sellVal}` : "Unavailable"}
        </div>
        <div className="metric-sub">Includes illustrative 3% buy-sell spread</div>
      </div>

      <div className="metric-card accent-emerald">
        <div className="metric-head">
          <span>Recurring Gold SIPs</span>
          <Repeat size={15} color="#059669" />
        </div>
        <div id="mSips" className="metric-val num" style={{ color: "var(--emerald-dark)" }}>
          {activeSips} active
        </div>
        <div id="mSpot" className="metric-sub num">
          {spotRate
            ? `Spot: Rs ${spotRate}/g (${portfolio?.price_source})`
            : "Spot rate unavailable"}
        </div>
      </div>
    </section>
  );
}
