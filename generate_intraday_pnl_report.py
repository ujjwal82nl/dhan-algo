from __future__ import annotations

"""
generate_intraday_pnl_report.py — Interactive intraday P&L line-graph report
built from Strategy Snapshot tables in logs/options_bot.log (and logs/archive/*.log.gz).

Usage:
    .venv/bin/python generate_intraday_pnl_report.py
    .venv/bin/python generate_intraday_pnl_report.py --out reports/intraday_pnl.html
"""

import argparse
import glob
import gzip
import json
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_FILE = BASE_DIR / "logs" / "options_bot.log"
ARCHIVE_GLOB = str(BASE_DIR / "logs" / "archive" / "options_bot_*.log.gz")
SNAPSHOT_CSV = BASE_DIR / "data" / "intraday_pnl_snapshots.csv"
REPORTS_DIR = BASE_DIR / "reports"

CSV_COLS = ["timestamp", "date", "time", "trade_id", "strategy", "symbol", "qty", "entry_price", "ltp", "pnl"]

SNAPSHOT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2}),\d+\s+\|\s+INFO\s+\|\s+\[([^\]]+)\]\[([^\]]+)\]\s+Strategy Snapshot:\s*$"
)


def _iter_log_lines():
    """Yield lines from archived .log.gz files (oldest first) and active options_bot.log."""
    for gz_path in sorted(glob.glob(ARCHIVE_GLOB)):
        with gzip.open(gz_path, "rt", encoding="utf-8", errors="replace") as f:
            for line in f:
                yield line.rstrip("\r\n")
    if LOG_FILE.exists():
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                yield line.rstrip("\r\n")


def sync_snapshots_csv():
    """
    Stage 1: Read logs and append only NEW Strategy Snapshot rows
    to data/intraday_pnl_snapshots.csv.
    """
    import csv

    SNAPSHOT_CSV.parent.mkdir(parents=True, exist_ok=True)
    last_ts = ""
    if SNAPSHOT_CSV.exists():
        with open(SNAPSHOT_CSV, "r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                ts = row.get("timestamp", "")
                if ts > last_ts:
                    last_ts = ts

    lines = list(_iter_log_lines())
    new_rows = []
    i = 0
    n = len(lines)

    while i < n:
        m = SNAPSHOT_RE.match(lines[i])
        if not m:
            i += 1
            continue

        day_str, time_str, trade_id, strategy = m.groups()
        ts_str = f"{day_str} {time_str}"
        i += 1

        # Skip snapshots already present in CSV
        if last_ts and ts_str <= last_ts:
            while i < n and lines[i].lstrip().startswith("|"):
                i += 1
            continue

        while i < n and lines[i].lstrip().startswith("|"):
            row = lines[i].strip()
            i += 1
            if row.startswith("| SYMBOL") or row.startswith("|:"):
                continue
            parts = [p.strip() for p in row.strip("|").split("|")]
            if len(parts) >= 5:
                try:
                    new_rows.append({
                        "timestamp": ts_str,
                        "date": day_str,
                        "time": time_str,
                        "trade_id": trade_id,
                        "strategy": strategy,
                        "symbol": parts[0],
                        "qty": int(float(parts[1])),
                        "entry_price": float(parts[2]),
                        "ltp": float(parts[3]),
                        "pnl": float(parts[4]),
                    })
                except ValueError:
                    continue

    if new_rows:
        file_exists = SNAPSHOT_CSV.exists() and SNAPSHOT_CSV.stat().st_size > 0
        with open(SNAPSHOT_CSV, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLS)
            if not file_exists:
                writer.writeheader()
            writer.writerows(new_rows)
    print(f"CSV sync complete: +{len(new_rows)} new leg rows -> {SNAPSHOT_CSV}")


def load_snapshots_from_csv():
    """
    Stage 2: Read data/intraday_pnl_snapshots.csv and group into
    {strategy: {date: [{"ts": ..., "trade_id": ..., "combined_pnl": ..., "legs": {...}}]}}.
    """
    import csv

    if not SNAPSHOT_CSV.exists():
        return {}

    grouped = {}
    with open(SNAPSHOT_CSV, "r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            strat = row["strategy"]
            day_str = row["date"]
            ts_str = row["timestamp"]
            tid = row["trade_id"]
            sym = row["symbol"]
            pnl = float(row["pnl"])
            key = (ts_str, tid)
            snap = grouped.setdefault(strat, {}).setdefault(day_str, {}).setdefault(
                key, {"ts": ts_str, "trade_id": tid, "combined_pnl": 0.0, "legs": {}}
            )
            snap["legs"][sym] = pnl
            snap["combined_pnl"] = round(sum(snap["legs"].values()), 2)

    data = {}
    for strat, days in grouped.items():
        data[strat] = {}
        for day_str, snaps in days.items():
            data[strat][day_str] = [snaps[k] for k in sorted(snaps.keys())]
    return data


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Intraday Strategy P&amp;L Explorer</title>
<script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: #0f1117; color: #e0e0e0; padding: 24px; }
  .container { max-width: 1320px; margin: 0 auto; }
  h1 { font-size: 22px; margin-bottom: 6px; }
  .sub { color: #8892a4; font-size: 13px; margin-bottom: 20px; }
  .controls { display: flex; flex-wrap: wrap; gap: 14px; align-items: center;
               background: #1e2130; border: 1px solid #2d3348; border-radius: 10px;
               padding: 14px 18px; margin-bottom: 18px; }
  .ctrl-group { display: flex; flex-direction: column; gap: 4px; }
  .ctrl-group label { font-size: 11px; color: #8892a4; text-transform: uppercase; letter-spacing: 0.5px; }
  select { background: #0f1117; color: #e0e0e0; border: 1px solid #2d3348;
            border-radius: 6px; padding: 7px 12px; font-size: 13px; min-width: 190px; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
           gap: 12px; margin-bottom: 18px; }
  .kpi { background: #1e2130; border: 1px solid #2d3348; border-radius: 10px; padding: 14px 16px; }
  .kpi .lbl { font-size: 11px; color: #8892a4; text-transform: uppercase; }
  .kpi .val { font-size: 20px; font-weight: 700; margin-top: 4px; }
  .pos { color: #2ecc71; }
  .neg { color: #e74c3c; }
  .chart-box { background: #1e2130; border: 1px solid #2d3348; border-radius: 10px; padding: 14px; }
  .tabs { display: flex; gap: 8px; margin-bottom: 18px; }
  .tab-btn { background: #1e2130; color: #8892a4; border: 1px solid #2d3348;
             border-radius: 8px; padding: 9px 18px; font-size: 13px; font-weight: 600;
             cursor: pointer; transition: all 0.15s; }
  .tab-btn:hover { color: #e0e0e0; border-color: #4a5578; }
  .tab-btn.active { background: #3498db; color: #ffffff; border-color: #3498db; }
  .tab-panel { display: none; }
  .tab-panel.active { display: block; }
</style>
</head>
<body>
<div class="container">
  <h1>Intraday Strategy P&amp;L Explorer</h1>
  <div class="sub">Parsed from Strategy Snapshot logs (120s intervals)</div>

  <div class="tabs">
    <button class="tab-btn active" id="tab-btn-intraday" onclick="switchTab('intraday')">Intraday View</button>
    <button class="tab-btn" id="tab-btn-positional" onclick="switchTab('positional')">Positional Strategy</button>
  </div>

  <div class="tab-panel active" id="tab-intraday">
  <div class="controls">
    <div class="ctrl-group">
      <label for="sel-strategy">Strategy</label>
      <select id="sel-strategy" onchange="onStrategyChange()"></select>
    </div>
    <div class="ctrl-group">
      <label for="sel-date">Date</label>
      <select id="sel-date" onchange="renderChart()"></select>
    </div>
    <div class="ctrl-group">
      <label for="sel-mode">Line View</label>
      <select id="sel-mode" onchange="renderChart()">
        <option value="both">Combined + Each Leg</option>
        <option value="combined">Combined P&amp;L Only</option>
        <option value="legs">Each Leg Only</option>
      </select>
    </div>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="lbl">First Snapshot P&amp;L</div><div class="val" id="kpi-open">-</div></div>
    <div class="kpi"><div class="lbl">Peak P&amp;L</div><div class="val" id="kpi-peak">-</div></div>
    <div class="kpi"><div class="lbl">Lowest P&amp;L</div><div class="val" id="kpi-low">-</div></div>
    <div class="kpi"><div class="lbl">Latest / EOD P&amp;L</div><div class="val" id="kpi-close">-</div></div>
    <div class="kpi"><div class="lbl">Snapshots</div><div class="val" id="kpi-count">-</div></div>
  </div>

  <div class="chart-box">
    <div id="pnl-chart" style="height:520px;"></div>
  </div>
  </div>

  <div class="tab-panel" id="tab-positional">
  <div class="controls">
    <div class="ctrl-group">
      <label for="pos-sel-strategy">Strategy</label>
      <select id="pos-sel-strategy" onchange="onPosStrategyChange()"></select>
    </div>
    <div class="ctrl-group">
      <label for="pos-sel-trade">Trade ID</label>
      <select id="pos-sel-trade" onchange="renderPosChart()"></select>
    </div>
    <div class="ctrl-group">
      <label for="pos-sel-mode">Line View</label>
      <select id="pos-sel-mode" onchange="renderPosChart()">
        <option value="both">Combined + Each Leg</option>
        <option value="combined">Combined P&amp;L Only</option>
        <option value="legs">Each Leg Only</option>
      </select>
    </div>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="lbl">First Snapshot P&amp;L</div><div class="val" id="pos-kpi-open">-</div></div>
    <div class="kpi"><div class="lbl">Peak P&amp;L</div><div class="val" id="pos-kpi-peak">-</div></div>
    <div class="kpi"><div class="lbl">Lowest P&amp;L</div><div class="val" id="pos-kpi-low">-</div></div>
    <div class="kpi"><div class="lbl">Latest / EOD P&amp;L</div><div class="val" id="pos-kpi-close">-</div></div>
    <div class="kpi"><div class="lbl">Snapshots</div><div class="val" id="pos-kpi-count">-</div></div>
  </div>

  <div class="chart-box">
    <div id="pos-pnl-chart" style="height:520px;"></div>
  </div>
  </div>
</div>

<script>
const DATA = __DATA_JSON__;

const selStrategy = document.getElementById("sel-strategy");
const selDate = document.getElementById("sel-date");
const selMode = document.getElementById("sel-mode");
const posSelStrategy = document.getElementById("pos-sel-strategy");
const posSelTrade = document.getElementById("pos-sel-trade");
const posSelMode = document.getElementById("pos-sel-mode");

const POS_DATA = {};
Object.keys(DATA).forEach(strat => {
  POS_DATA[strat] = {};
  Object.keys(DATA[strat]).sort().forEach(day => {
    DATA[strat][day].forEach(p => {
      const tid = p.trade_id || "UNKNOWN";
      if (!POS_DATA[strat][tid]) POS_DATA[strat][tid] = [];
      POS_DATA[strat][tid].push(p);
    });
  });
  Object.keys(POS_DATA[strat]).forEach(tid => {
    POS_DATA[strat][tid].sort((a, b) => a.ts.localeCompare(b.ts));
  });
});

function switchTab(tab) {
  document.getElementById("tab-btn-intraday").classList.toggle("active", tab === "intraday");
  document.getElementById("tab-btn-positional").classList.toggle("active", tab === "positional");
  document.getElementById("tab-intraday").classList.toggle("active", tab === "intraday");
  document.getElementById("tab-positional").classList.toggle("active", tab === "positional");
  if (tab === "positional") {
    Plotly.Plots.resize("pos-pnl-chart");
  } else {
    Plotly.Plots.resize("pnl-chart");
  }
}

function fmtRs(v) {
  const sign = v >= 0 ? "+" : "-";
  return sign + "&#x20B9;" + Math.abs(v).toLocaleString("en-IN", {maximumFractionDigits: 0});
}

function setKpi(id, val, isCount=false) {
  const el = document.getElementById(id);
  if (isCount) {
    el.textContent = val;
    el.className = "val";
    return;
  }
  el.innerHTML = fmtRs(val);
  el.className = "val " + (val >= 0 ? "pos" : "neg");
}

function init() {
  const strategies = Object.keys(DATA).sort();
  if (!strategies.length) {
    document.getElementById("pnl-chart").innerHTML =
      "<p style='color:#8892a4;padding:30px'>No Strategy Snapshot entries found in logs.</p>";
    return;
  }
  strategies.forEach(s => {
    const opt = document.createElement("option");
    opt.value = s;
    opt.textContent = s;
    selStrategy.appendChild(opt);
    if (s !== "intradayShortSell") {
      const posOpt = document.createElement("option");
      posOpt.value = s;
      posOpt.textContent = s;
      posSelStrategy.appendChild(posOpt);
    }
  });
  onStrategyChange();
  onPosStrategyChange();
}

function onStrategyChange() {
  const strat = selStrategy.value;
  const dates = Object.keys(DATA[strat] || {}).sort();
  selDate.innerHTML = "";
  dates.forEach(d => {
    const opt = document.createElement("option");
    opt.value = d;
    opt.textContent = d;
    selDate.appendChild(opt);
  });
  if (dates.length) {
    selDate.value = dates[dates.length - 1];
  }
  renderChart();
}

function renderChart() {
  const strat = selStrategy.value;
  const day = selDate.value;
  const mode = selMode.value;
  const points = (DATA[strat] && DATA[strat][day]) || [];
  renderPnlView(
    points, mode, `${strat} — ${day}`, "Time (IST)", "pnl-chart",
    ["kpi-open", "kpi-peak", "kpi-low", "kpi-close", "kpi-count"]
  );
}

function onPosStrategyChange() {
  const strat = posSelStrategy.value;
  const trades = Object.keys(POS_DATA[strat] || {}).sort((a, b) => {
    const tsA = POS_DATA[strat][a][0]?.ts || "";
    const tsB = POS_DATA[strat][b][0]?.ts || "";
    return tsB.localeCompare(tsA);
  });
  posSelTrade.innerHTML = "";
  trades.forEach(tid => {
    const pts = POS_DATA[strat][tid];
    const d0 = pts[0].ts.slice(0, 10);
    const d1 = pts[pts.length - 1].ts.slice(0, 10);
    const opt = document.createElement("option");
    opt.value = tid;
    opt.textContent = d0 === d1 ? `${tid} (${d0})` : `${tid} (${d0} → ${d1})`;
    posSelTrade.appendChild(opt);
  });
  renderPosChart();
}

function renderPosChart() {
  const strat = posSelStrategy.value;
  const tid = posSelTrade.value;
  const mode = posSelMode.value;
  const points = (POS_DATA[strat] && POS_DATA[strat][tid]) || [];
  if (!points.length) return;
  const d0 = points[0].ts.slice(0, 10);
  const d1 = points[points.length - 1].ts.slice(0, 10);
  const span = d0 === d1 ? d0 : `${d0} to ${d1}`;
  renderPnlView(
    points, mode, `${strat} — ${tid} (${span})`, "Date & Time (IST)", "pos-pnl-chart",
    ["pos-kpi-open", "pos-kpi-peak", "pos-kpi-low", "pos-kpi-close", "pos-kpi-count"]
  );
}

function renderPnlView(points, mode, title, xTitle, chartId, kpiIds) {
  if (!points.length) return;

  const xs = points.map(p => p.ts);
  const combined = points.map(p => p.combined_pnl);

  setKpi(kpiIds[0], combined[0]);
  setKpi(kpiIds[1], Math.max(...combined));
  setKpi(kpiIds[2], Math.min(...combined));
  setKpi(kpiIds[3], combined[combined.length - 1]);
  setKpi(kpiIds[4], points.length, true);

  const traces = [];
  if (mode === "both" || mode === "combined") {
    traces.push({
      x: xs, y: combined, name: "Combined P&L",
      type: "scatter", mode: "lines+markers",
      line: { color: "#3498db", width: 3 }, marker: { size: 4 },
    });
  }

  if (mode === "both" || mode === "legs") {
    const legNames = new Set();
    points.forEach(p => Object.keys(p.legs).forEach(k => legNames.add(k)));
    Array.from(legNames).sort().forEach(sym => {
      traces.push({
        x: xs,
        y: points.map(p => (sym in p.legs ? p.legs[sym] : null)),
        name: sym,
        type: "scatter", mode: "lines",
        line: { width: 1.8 },
        connectgaps: false,
      });
    });
  }

  const layout = {
    title: { text: title, font: { color: "#e0e0e0", size: 15 } },
    paper_bgcolor: "#1e2130", plot_bgcolor: "#1e2130",
    font: { color: "#e0e0e0", size: 12 },
    xaxis: { title: xTitle, gridcolor: "#2d3348" },
    yaxis: { title: "P&L (₹)", gridcolor: "#2d3348", zeroline: true, zerolinecolor: "#8892a4" },
    legend: { orientation: "h", y: -0.18 },
    margin: { t: 45, l: 65, r: 25, b: 80 },
    hovermode: "x unified",
  };

  Plotly.newPlot(chartId, traces, layout, { displaylogo: false, responsive: true });
}

init();
</script>
</body>
</html>
"""


def build_intraday_report(out_path: Path, skip_sync: bool = False):
    if not skip_sync:
        sync_snapshots_csv()
    data = load_snapshots_from_csv()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    html = HTML_TEMPLATE.replace("__DATA_JSON__", json.dumps(data))
    out_path.write_text(html, encoding="utf-8")
    total_pts = sum(len(pts) for strat in data.values() for pts in strat.values())
    print(f"Intraday P&L report generated: {out_path} ({len(data)} strategies, {total_pts} snapshots)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate interactive intraday P&L report from logs via CSV cache")
    parser.add_argument("--out", default=str(REPORTS_DIR / "intraday_pnl_report.html"), help="Output HTML path")
    parser.add_argument("--skip-sync", action="store_true", help="Generate HTML directly from CSV without scanning logs")
    args = parser.parse_args()
    build_intraday_report(Path(args.out), skip_sync=args.skip_sync)
