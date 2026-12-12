import os
import requests
import pandas as pd
import yfinance as yf
import plotly.graph_objects as go
from plotly.subplots import make_subplots

PERIOD = "1H"
CSV_FILE = "soxl_history.csv"
HTML_FILE = "index.html"

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

def to_kst(ts_ms):
    return pd.to_datetime(ts_ms, unit="ms", utc=True).tz_convert("Asia/Seoul").tz_localize(None)

def fetch_okx_ls_series(endpoint, inst_id, period="1H", limit="100"):
    url = f"https://www.okx.com/api/v5/rubik/stat/contracts/{endpoint}"
    res = requests.get(
        url,
        params={"instId": inst_id, "period": period, "limit": limit},
        headers=headers,
        timeout=15,
    ).json()

    if res.get("code") != "0" or not res.get("data"):
        return pd.DataFrame(columns=["Date", "Ratio"])

    records = []
    for row in res["data"]:
        ts = int(row[0])
        if len(row) == 2:
            val = float(row[1])
        elif len(row) >= 4:
            val = float(row[3])
        elif len(row) == 3 and float(row[2]) != 0:
            val = float(row[1]) / float(row[2])
        else:
            continue
        records.append({"Date": to_kst(ts), "Ratio": val})

    return pd.DataFrame(records).sort_values("Date").reset_index(drop=True)

# 1. OKX SOXL 티커 확인
target_inst = "SOXL-USDT-SWAP"
try:
    inst_res = requests.get(
        "https://www.okx.com/api/v5/public/instruments",
        params={"instType": "SWAP"},
        headers=headers,
        timeout=15,
    ).json()
    if inst_res.get("code") == "0":
        soxl_list = [i["instId"] for i in inst_res.get("data", []) if "SOXL" in i.get("instId", "")]
        if soxl_list:
            target_inst = soxl_list[0]
except Exception:
    pass

# 2. 3개 지표 수집
df_retail = fetch_okx_ls_series("long-short-account-ratio-contract", target_inst, PERIOD).rename(columns={"Ratio": "Retail"})
df_whale_acc = fetch_okx_ls_series("long-short-account-ratio-contract-top-trader", target_inst, PERIOD).rename(columns={"Ratio": "Whale_Account"})
df_whale_pos = fetch_okx_ls_series("long-short-position-ratio-contract-top-trader", target_inst, PERIOD).rename(columns={"Ratio": "Whale_Position"})

available_dfs = [d for d in [df_retail, df_whale_acc, df_whale_pos] if not d.empty]
if not available_dfs:
    raise RuntimeError("OKX 롱/숏 비율 데이터를 불러오지 못했습니다.")

# 3. 가격 데이터 수집
cd_res = requests.get(
    "https://www.okx.com/api/v5/market/candles",
    params={"instId": target_inst, "bar": PERIOD, "limit": "100"},
    headers=headers,
    timeout=15,
).json()

if cd_res.get("code") == "0" and cd_res.get("data"):
    raw_cd = [row[:5] for row in cd_res["data"]]
    df_price = pd.DataFrame(raw_cd, columns=["ts", "o", "h", "l", "Price"])
    df_price["Date"] = pd.to_datetime(pd.to_numeric(df_price["ts"]), unit="ms", utc=True).dt.tz_convert("Asia/Seoul").dt.tz_localize(None)
    df_price["Price"] = pd.to_numeric(df_price["Price"])
    df_price = df_price[["Date", "Price"]].sort_values("Date").reset_index(drop=True)
else:
    sp = yf.download("SOXL", period="1mo", interval="1h", progress=False)
    if isinstance(sp.columns, pd.MultiIndex):
        sp.columns = sp.columns.get_level_values(0)
    df_price = sp[["Close"]].reset_index()
    df_price.columns = ["Date", "Price"]
    dt_series = pd.to_datetime(df_price["Date"])
    if dt_series.dt.tz is not None:
        df_price["Date"] = dt_series.dt.tz_convert("Asia/Seoul").dt.tz_localize(None)
    else:
        df_price["Date"] = dt_series.dt.tz_localize("UTC").dt.tz_convert("Asia/Seoul").dt.tz_localize(None)
    df_price = df_price.sort_values("Date").reset_index(drop=True)

# 4. 신규 데이터 병합 후 기존 누적 CSV와 결합
new_df = available_dfs[0][["Date"]].copy()
for sub_df in available_dfs:
    new_df = pd.merge(new_df, sub_df, on="Date", how="outer")
new_df = new_df.sort_values("Date").reset_index(drop=True)
new_df = pd.merge_asof(new_df, df_price, on="Date", direction="backward")
new_df["Price"] = new_df["Price"].ffill().bfill()

if os.path.exists(CSV_FILE):
    old_df = pd.read_csv(CSV_FILE, parse_dates=["Date"])
    base_df = pd.concat([old_df, new_df], ignore_index=True)
    base_df = base_df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
else:
    base_df = new_df

base_df.to_csv(CSV_FILE, index=False)

# 5. Plotly 차트 생성
fig = make_subplots(
    rows=2,
    cols=1,
    shared_xaxes=True,
    vertical_spacing=0.09,
    row_heights=[0.36, 0.64],
    specs=[[{"secondary_y": False}], [{"secondary_y": True}]],
    subplot_titles=(
        f"{target_inst} 단독 가격 차트 ({PERIOD}, KST)",
        "Retail & Whale Account (좌측 축) vs. Whale Position (우측 축)",
    ),
)

fig.add_trace(
    go.Scatter(x=base_df["Date"], y=base_df["Price"], name="SOXL 가격 ($)", line=dict(color="#ff7f0e", width=1.8)),
    row=1, col=1, secondary_y=False,
)

for col_name, label, color in [
    ("Retail", "Retail (전체 계정 - 좌)", "#1f77b4"),
    ("Whale_Account", "Whale Account (상위 5% 계정 - 좌)", "#9467bd"),
]:
    if col_name in base_df.columns and base_df[col_name].notna().any():
        long_pct = (base_df[col_name] / (1 + base_df[col_name]) * 100).round(1)
        fig.add_trace(
            go.Scatter(
                x=base_df["Date"], y=base_df[col_name], name=label,
                line=dict(color=color, width=1.7), customdata=long_pct,
                hovertemplate=f"{label}: %{{y:.2f}} (롱 %{{customdata}}%)<extra></extra>",
            ),
            row=2, col=1, secondary_y=False,
        )

if "Whale_Position" in base_df.columns and base_df["Whale_Position"].notna().any():
    wp_long_pct = (base_df["Whale_Position"] / (1 + base_df["Whale_Position"]) * 100).round(1)
    fig.add_trace(
        go.Scatter(
            x=base_df["Date"], y=base_df["Whale_Position"], name="Whale Position (우)",
            line=dict(color="#d62728", width=2.0), customdata=wp_long_pct,
            hovertemplate="Whale Position: %{y:.3f} (롱 %{customdata}%)<extra></extra>",
        ),
        row=2, col=1, secondary_y=True,
    )

last_time_str = base_df["Date"].max().strftime("%Y-%m-%d %H:%M KST")
fig.update_layout(
    title=f"OKX {target_inst} (최종 갱신: {last_time_str})",
    hovermode="x unified",
    template="plotly_white",
    height=680,
    margin=dict(l=20, r=25, t=75, b=20),
    legend=dict(orientation="h", y=1.06, x=0.5, xanchor="center"),
    xaxis2=dict(rangeslider=dict(visible=True, thickness=0.05), type="date"),
)

fig.update_yaxes(title_text="SOXL Price ($)", row=1, col=1)
fig.update_yaxes(title_text="Account Ratio (좌측)", row=2, col=1, secondary_y=False)
fig.update_yaxes(title_text="Whale Position (우측)", title_font=dict(color="#d62728"), tickfont=dict(color="#d62728"), showgrid=False, row=2, col=1, secondary_y=True)

# 6. 하단 비교 표용 JSON 데이터 직렬화
export_df = base_df.copy()
for col in ["Retail", "Whale_Account", "Whale_Position", "Price"]:
    if col not in export_df.columns:
        export_df[col] = None

export_df["DateStr"] = export_df["Date"].dt.strftime("%Y-%m-%d %H:%M")
export_df["TsMs"] = (export_df["Date"] - pd.Timestamp("1970-01-01")) // pd.Timedelta("1ms")
history_json = export_df[["DateStr", "TsMs", "Retail", "Whale_Account", "Whale_Position"]].to_json(orient="records")

chart_div = fig.to_html(full_html=False, include_plotlyjs="cdn")

full_html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate" />
  <title>OKX {target_inst} 롱/숏 비율 대시보드</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 8px 10px 32px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans KR", sans-serif;
      background-color: #f8fafc;
      color: #1e293b;
    }}
    .chart-wrapper {{
      max-width: 1200px;
      margin: 0 auto 14px;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 12px;
      padding: 6px;
      box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }}
    .table-card {{
      max-width: 1200px;
      margin: 0 auto;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 12px;
      padding: 16px;
      box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }}
    .card-header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
    }}
    .card-title {{
      font-size: 16px;
      font-weight: 700;
      color: #0f172a;
    }}
    .controls {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
    }}
    .preset-btn {{
      border: 1px solid #cbd5e1;
      background: #f8fafc;
      color: #334155;
      padding: 5px 9px;
      border-radius: 6px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .preset-btn.active {{
      background: #0f172a;
      color: #ffffff;
      border-color: #0f172a;
    }}
    select#time-select {{
      padding: 6px 10px;
      border: 1px solid #94a3b8;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 600;
      background: #ffffff;
      color: #0f172a;
      cursor: pointer;
    }}
    .table-scroll {{
      width: 100%;
      overflow-x: auto;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      min-width: 480px;
      font-size: 14px;
    }}
    th, td {{
      padding: 11px 10px;
      border-bottom: 1px solid #e2e8f0;
      text-align: right;
    }}
    th:first-child, td:first-child {{
      text-align: left;
    }}
    th {{
      background-color: #f1f5f9;
      color: #475569;
      font-weight: 700;
      font-size: 12.5px;
    }}
    .th-sub {{
      display: block;
      font-size: 11px;
      font-weight: 500;
      color: #64748b;
      margin-top: 2px;
    }}
    .metric-name {{
      font-weight: 700;
      color: #0f172a;
    }}
    .metric-desc {{
      display: block;
      font-size: 11px;
      color: #64748b;
      margin-top: 2px;
    }}
    .val-main {{
      font-weight: 700;
      font-size: 15px;
    }}
    .val-sub {{
      display: block;
      font-size: 11px;
      color: #64748b;
    }}
    .up {{
      color: #d62728;
      font-weight: 700;
    }}
    .down {{
      color: #1f77b4;
      font-weight: 700;
    }}
    .flat {{
      color: #64748b;
      font-weight: 600;
    }}
  </style>
</head>
<body>
  <div class="chart-wrapper">
    {chart_div}
  </div>

  <div class="table-card">
    <div class="card-header">
      <div class="card-title">세력별 롱/숏 비율 시점 비교</div>
      <div class="controls">
        <button class="preset-btn" data-hours="1">1시간 전</button>
        <button class="preset-btn" data-hours="6">6시간 전</button>
        <button class="preset-btn" data-hours="12">12시간 전</button>
        <button class="preset-btn active" data-hours="24">24시간 전</button>
        <button class="preset-btn" data-hours="72">3일 전</button>
        <button class="preset-btn" data-hours="168">7일 전</button>
        <select id="time-select" aria-label="비교 시간 선택"></select>
      </div>
    </div>

    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>지표</th>
            <th>현재 값<span class="th-sub" id="latest-time-label">-</span></th>
            <th>비교 시점 값<span class="th-sub" id="compare-time-label">-</span></th>
            <th>변화 (차이 / %)</th>
          </tr>
        </thead>
        <tbody id="comparison-tbody"></tbody>
      </table>
    </div>
  </div>

  <script>
    const historyData = {history_json};
    const metrics = [
      {{ key: "Retail", label: "Retail", desc: "전체 계정 롱/숏 비율", digits: 2, color: "#1f77b4" }},
      {{ key: "Whale_Account", label: "Whale Account", desc: "상위 5% 계정 비율", digits: 2, color: "#9467bd" }},
      {{ key: "Whale_Position", label: "Whale Position", desc: "상위 5% 포지션 규모 비율", digits: 3, color: "#d62728" }}
    ];

    const selectEl = document.getElementById("time-select");
    const tbodyEl = document.getElementById("comparison-tbody");
    const latestLabelEl = document.getElementById("latest-time-label");
    const compareLabelEl = document.getElementById("compare-time-label");
    const presetBtns = document.querySelectorAll(".preset-btn");

    function findClosestIndex(targetTsMs) {{
      let bestIdx = 0;
      let minDiff = Infinity;
      for (let i = 0; i < historyData.length; i++) {{
        const diff = Math.abs(historyData[i].TsMs - targetTsMs);
        if (diff < minDiff) {{
          minDiff = diff;
          bestIdx = i;
        }}
      }}
      return bestIdx;
    }}

    function formatValueCell(val, digits) {{
      if (val === null || val === undefined || isNaN(val)) {{
        return '<span class="val-main">-</span>';
      }}
      const longPct = (val / (1 + val) * 100).toFixed(1);
      return `<span class="val-main">${{val.toFixed(digits)}}</span><span class="val-sub">(롱 ${{longPct}}%)</span>`;
    }}

    function formatDiffCell(curr, prev, digits) {{
      if (curr === null || prev === null || curr === undefined || prev === undefined || isNaN(curr) || isNaN(prev)) {{
        return '<span class="flat">-</span>';
      }}
      const diff = curr - prev;
      const pct = prev !== 0 ? (diff / prev) * 100 : 0;
      const sign = diff > 0 ? "+" : "";
      if (diff > 0) {{
        return `<span class="up">▲ ${{sign}}${{diff.toFixed(digits)}} (${{sign}}${{pct.toFixed(2)}}%)</span>`;
      }} else if (diff < 0) {{
        return `<span class="down">▼ ${{diff.toFixed(digits)}} (${{pct.toFixed(2)}}%)</span>`;
      }}
      return `<span class="flat">0.00 (0.00%)</span>`;
    }}

    function renderTable(compareIdx) {{
      if (!historyData.length) return;
      const latestRow = historyData[historyData.length - 1];
      const compareRow = historyData[compareIdx];

      latestLabelEl.textContent = latestRow.DateStr + " KST";
      compareLabelEl.textContent = compareRow.DateStr + " KST";

      tbodyEl.innerHTML = metrics.map(m => {{
        const currVal = latestRow[m.key];
        const compVal = compareRow[m.key];
        return `
          <tr>
            <td>
              <span class="metric-name" style="color:${{m.color}};">● ${{m.label}}</span>
              <span class="metric-desc">${{m.desc}}</span>
            </td>
            <td>${{formatValueCell(currVal, m.digits)}}</td>
            <td>${{formatValueCell(compVal, m.digits)}}</td>
            <td>${{formatDiffCell(currVal, compVal, m.digits)}}</td>
          </tr>
        `;
      }}).join("");
    }}

    function init() {{
      if (!historyData.length) return;
      const latestRow = historyData[historyData.length - 1];

      // 최신 시간부터 과거 순으로 드롭다운 옵션 생성
      for (let i = historyData.length - 1; i >= 0; i--) {{
        const row = historyData[i];
        const hoursAgo = Math.round((latestRow.TsMs - row.TsMs) / (1000 * 60 * 60));
        const opt = document.createElement("option");
        opt.value = i;
        opt.textContent = hoursAgo === 0
          ? `${{row.DateStr}} (최신)`
          : `${{row.DateStr}} (${{hoursAgo}}시간 전)`;
        selectEl.appendChild(opt);
      }}

      // 기본값: 24시간 전 데이터 선택
      const defaultIdx = findClosestIndex(latestRow.TsMs - 24 * 3600 * 1000);
      selectEl.value = defaultIdx;
      renderTable(defaultIdx);

      selectEl.addEventListener("change", (e) => {{
        presetBtns.forEach(b => b.classList.remove("active"));
        renderTable(Number(e.target.value));
      }});

      presetBtns.forEach(btn => {{
        btn.addEventListener("click", () => {{
          presetBtns.forEach(b => b.classList.remove("active"));
          btn.classList.add("active");
          const hours = Number(btn.dataset.hours);
          const targetIdx = findClosestIndex(latestRow.TsMs - hours * 3600 * 1000);
          selectEl.value = targetIdx;
          renderTable(targetIdx);
        }});
      }});
    }}

    init();
  </script>
</body>
</html>
"""

with open(HTML_FILE, "w", encoding="utf-8") as f:
    f.write(full_html)
