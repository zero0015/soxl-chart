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

# 5. 차트 생성 및 index.html 저장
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
    height=740,
    margin=dict(l=20, r=25, t=75, b=20),
    legend=dict(orientation="h", y=1.06, x=0.5, xanchor="center"),
    xaxis2=dict(rangeslider=dict(visible=True, thickness=0.05), type="date"),
)

fig.update_yaxes(title_text="SOXL Price ($)", row=1, col=1)
fig.update_yaxes(title_text="Account Ratio (좌측)", row=2, col=1, secondary_y=False)
fig.update_yaxes(title_text="Whale Position (우측)", title_font=dict(color="#d62728"), tickfont=dict(color="#d62728"), showgrid=False, row=2, col=1, secondary_y=True)

fig.write_html(HTML_FILE, include_plotlyjs="cdn")
