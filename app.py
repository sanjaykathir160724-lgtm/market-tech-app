import gzip
import json
import os
import uuid
from datetime import datetime, timedelta
from urllib.parse import quote

import pandas as pd
import plotly.graph_objects as go
import pytz
import requests
import streamlit as st

# ---------------- Page Config ----------------
st.set_page_config(page_title="Market.tech", layout="wide", initial_sidebar_state="collapsed")

IST = pytz.timezone("Asia/Kolkata")
BASE_URL = "https://api.upstox.com"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"

PAPER_DB_FILE = "paper_trades.json"
DAILY_SCAN_FILE = "daily_scan.json"
NOTIFY_LOG_FILE = "notify_log.json"

# ---------------- Official NSE 2027 Trading Holidays (Weekdays) ----------------
NSE_HOLIDAYS_2027 = {
    "2027-01-26": "Republic Day",
    "2027-03-10": "Id-Ul-Fitr (Ramzan Eid)",
    "2027-03-22": "Holi",
    "2027-03-26": "Good Friday",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2027-04-15": "Shri Ram Navami",
    "2027-04-19": "Shri Mahavir Jayanti",
    "2027-05-17": "Bakri Id",
    "2027-06-16": "Muharram",
    "2027-10-29": "Diwali Laxmi Pujan (Muhurat Trading)",
}

NIFTY_50_SET = {
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
    "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BPCL",
    "BHARTIARTL", "BRITANNIA", "CIPLA", "COALINDIA", "DRREDDY",
    "EICHERMOT", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE",
    "HEROMOTOCO", "HINDALCO", "HINDUNILVR", "ICICIBANK", "INDUSINDBK",
    "INFY", "ITC", "JSWSTEEL", "KOTAKBANK", "LT",
    "M&M", "MARUTI", "NESTLEIND", "NTPC", "ONGC",
    "POWERGRID", "RELIANCE", "SBILIFE", "SHRIRAMFIN", "SBIN",
    "SUNPHARMA", "TCS", "TATACONSUM", "TATAMOTORS", "TATASTEEL",
    "TECHM", "TITAN", "TRENT", "ULTRACEMCO", "WIPRO",
}

# ---------------- Secrets & Notification Config ----------------
def get_secret(key: str, default: str = "") -> str:
    try:
        return str(st.secrets.get(key, default)).strip()
    except Exception:
        return default

TOKEN = get_secret("UPSTOX_ANALYTICS_TOKEN")
NTFY_TOPIC = get_secret("NTFY_TOPIC", "sanjay_market_alerts_2027")
APP_BASE_URL = get_secret("APP_BASE_URL", "")

# ---------------- Market Schedule Check (9:00 AM – 4:00 PM IST, Working Days) ----------------
def get_market_refresh_status():
    now_ist = datetime.now(IST)
    date_str = now_ist.strftime("%Y-%m-%d")
    if now_ist.weekday() >= 5:
        return False, None, f"Weekend ({now_ist.strftime('%A')}) — Auto-refresh OFF"
    if date_str in NSE_HOLIDAYS_2027:
        return False, None, f"NSE Holiday: {NSE_HOLIDAYS_2027[date_str]} — Auto-refresh OFF"
    minutes_now = now_ist.hour * 60 + now_ist.minute
    if (9 * 60) <= minutes_now < (16 * 60):
        return True, 3, "LIVE (9:00 AM – 4:00 PM IST) • Auto-refresh: 3s"
    return False, None, f"Market Closed ({now_ist.strftime('%I:%M %p IST')}) — Auto-refresh OFF"

MARKET_LIVE, REFRESH_SEC, MARKET_STATUS_TEXT = get_market_refresh_status()

# ---------------- Push Notification Helper ----------------
def load_notify_log() -> dict:
    if not os.path.exists(NOTIFY_LOG_FILE):
        return {}
    try:
        with open(NOTIFY_LOG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_notify_log(data: dict):
    try:
        with open(NOTIFY_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass

def send_mobile_notification(title: str, message: str, sym: str, ikey: str, dedup_key: str = ""):
    if not NTFY_TOPIC:
        return
    if dedup_key:
        log = load_notify_log()
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        if log.get(dedup_key) == today_str:
            return
        log[dedup_key] = today_str
        save_notify_log(log)

    headers = {
        "Title": title.encode("ascii", "ignore").decode("ascii"),
        "Priority": "high",
        "Tags": "chart_with_upwards_trend",
    }
    if APP_BASE_URL:
        click_url = f"{APP_BASE_URL.rstrip('/')}/?sym={quote(sym)}&key={quote(ikey)}"
        headers["Click"] = click_url

    try:
        requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=message.encode("utf-8"),
            headers=headers,
            timeout=5,
        )
    except Exception:
        pass

# ---------------- Safe HTML Table Helper ----------------
def render_html_table(df: pd.DataFrame):
    html_table = df.to_html(index=False, classes="up-clean-table", border=0)
    st.markdown(f"<div class='up-table-wrap'>{html_table}</div>", unsafe_allow_html=True)

# ---------------- Local JSON Storage Helpers ----------------
def load_paper_trades() -> list[dict]:
    if not os.path.exists(PAPER_DB_FILE):
        return []
    try:
        with open(PAPER_DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []

def save_paper_trades(trades: list[dict]):
    with open(PAPER_DB_FILE, "w", encoding="utf-8") as f:
        json.dump(trades, f, indent=2, ensure_ascii=False)

def add_paper_trade(sym: str, ikey: str, side: str, lot_size: int, entry: float, sl: float, target: float, note: str = "Auto"):
    trades = load_paper_trades()
    if any(t["symbol"] == sym.upper() and t["status"] in ("OPEN", "HEDGED") for t in trades):
        return None
    now_ist = datetime.now(IST)
    trade = {
        "id": str(uuid.uuid4())[:8],
        "month": now_ist.strftime("%Y-%m"),
        "symbol": sym.upper(),
        "instrument_key": ikey,
        "side": side.upper(),
        "qty": int(lot_size),
        "open_date": now_ist.strftime("%Y-%m-%d %H:%M"),
        "close_date": "",
        "entry": round(float(entry), 2),
        "sl": round(float(sl), 2),
        "target": round(float(target), 2),
        "exit_price": None,
        "exit_reason": "",
        "pnl": 0.0,
        "status": "OPEN",
        "note": note,
        "hedge_active": False,
        "hedge_type": "",
        "hedge_strike": None,
        "hedge_key": "",
        "hedge_expiry": "",
        "hedge_entry": 0.0,
        "hedge_exit": None,
        "hedge_open_date": "",
        "hedge_pnl": 0.0,
    }
    trades.append(trade)
    save_paper_trades(trades)

    send_mobile_notification(
        title=f"ENTRY: {side.upper()} {sym.upper()}",
        message=f"Spot: ₹{entry:,.2f} | SL/Hedge: ₹{sl:,.2f} | Target: ₹{target:,.2f} ({note})",
        sym=sym.upper(),
        ikey=ikey,
        dedup_key=f"ENTRY_{sym.upper()}_{side.upper()}",
    )
    return trade

def close_paper_trade(trade_id: str, exit_price: float, exit_reason: str, hedge_exit_price: float | None = None):
    trades = load_paper_trades()
    now_ist = datetime.now(IST)
    closed_trade = None
    for t in trades:
        if t["id"] == trade_id and t["status"] in ("OPEN", "HEDGED"):
            ep = round(float(exit_price), 2)
            diff = (ep - t["entry"]) if t["side"] == "BUY" else (t["entry"] - ep)
            fut_pnl = round(diff * t["qty"], 2)

            hedge_pnl = 0.0
            if t.get("hedge_active"):
                hp = round(float(hedge_exit_price if hedge_exit_price is not None else t.get("hedge_entry", 0.0)), 2)
                t["hedge_exit"] = hp
                hedge_pnl = round((hp - float(t.get("hedge_entry", 0.0))) * t["qty"], 2)
                t["hedge_pnl"] = hedge_pnl

            t["exit_price"] = ep
            t["exit_reason"] = exit_reason
            t["close_date"] = now_ist.strftime("%Y-%m-%d %H:%M")
            t["pnl"] = round(fut_pnl + hedge_pnl, 2)
            t["status"] = "CLOSED"
            closed_trade = t
            break
    save_paper_trades(trades)

    if closed_trade:
        send_mobile_notification(
            title=f"EXIT ({exit_reason}): {closed_trade['symbol']}",
            message=f"Exit: ₹{closed_trade['exit_price']:,.2f} | Net P&L: ₹{closed_trade['pnl']:,.2f}",
            sym=closed_trade["symbol"],
            ikey=closed_trade["instrument_key"],
            dedup_key=f"EXIT_{closed_trade['id']}",
        )

def activate_hedge(trade_id: str, hedge_type: str, strike: float, hedge_key: str, expiry: str, hedge_entry: float):
    trades = load_paper_trades()
    now_ist = datetime.now(IST)
    hedged_trade = None
    for t in trades:
        if t["id"] == trade_id and t["status"] == "OPEN" and not t.get("hedge_active"):
            t["status"] = "HEDGED"
            t["hedge_active"] = True
            t["hedge_type"] = hedge_type
            t["hedge_strike"] = strike
            t["hedge_key"] = hedge_key
            t["hedge_expiry"] = expiry
            t["hedge_entry"] = round(float(hedge_entry), 2)
            t["hedge_open_date"] = now_ist.strftime("%Y-%m-%d %H:%M")
            hedged_trade = t
            break
    save_paper_trades(trades)

    if hedged_trade:
        send_mobile_notification(
            title=f"SL/HEDGE: {hedged_trade['symbol']}",
            message=f"SL Hit! Auto Hedge bought: {hedge_type} {strike} @ ₹{hedge_entry:,.2f}",
            sym=hedged_trade["symbol"],
            ikey=hedged_trade["instrument_key"],
            dedup_key=f"HEDGE_{hedged_trade['id']}",
        )

def load_daily_scan() -> dict:
    if not os.path.exists(DAILY_SCAN_FILE):
        return {}
    try:
        with open(DAILY_SCAN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_daily_scan(data: dict):
    with open(DAILY_SCAN_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

# ---------------- Session State & Deep-Link ----------------
defaults = {
    "view_mode": "home",       # home | detail | option_chain
    "selected_sym": "NIFTY 50",
    "selected_key": "NSE_INDEX|Nifty 50",
    "spot_return_sym": "NIFTY 50",
    "spot_return_key": "NSE_INDEX|Nifty 50",
    "detail_is_future": False,
    "oc_show_all": False,
    "oc_mode": "SPOT",         # SPOT | FUTURES
    "last_quotes": {},
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v

qp_sym = st.query_params.get("sym")
qp_key = st.query_params.get("key")
if qp_sym and qp_key:
    st.session_state.selected_sym = qp_sym
    st.session_state.selected_key = qp_key
    st.session_state.spot_return_sym = qp_sym
    st.session_state.spot_return_key = qp_key
    st.session_state.detail_is_future = qp_key.startswith("NSE_FO|")
    st.session_state.view_mode = "detail"
    st.query_params.clear()

# ---------------- Light Theme CSS (with Derivatives Option Chain styling) ----------------
st.markdown("""
<style>
    header[data-testid="stHeader"] { height: 0.5rem; background: transparent; pointer-events: none; }
    div[data-testid="stToolbar"] { pointer-events: none; }
    .stApp { background-color: #ffffff; color: #111827; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    .block-container {
        padding-top: 1.4rem !important;
        padding-bottom: 0.6rem !important;
        padding-left: 0.7rem !important;
        padding-right: 0.7rem !important;
        max-width: 100% !important;
    }
    .status-pill { display: inline-block; padding: 4px 12px; border-radius: 999px; font-size: 12px; font-weight: 700; margin-bottom: 8px; }
    .pill-live { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
    .pill-off { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
    .up-green { color: #059669; font-weight: 700; }
    .up-red { color: #dc2626; font-weight: 700; }
    .up-brand { background: #5b21b6; color: #ffffff; font-weight: 800; font-size: 16px; padding: 9px 12px; border-radius: 8px; display: inline-block; }
    .up-ltp { font-size: 17px; font-weight: 800; text-align: right; }
    .up-chg { font-size: 13px; font-weight: 600; text-align: right; }
    .up-card {
        background: #ffffff; border: 1px solid #e5e7eb; border-radius: 12px;
        padding: 16px 18px; margin-bottom: 12px; color: #111827;
        box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }
    .up-buy-card { border: 2px solid #059669; background: #ecfdf5; }
    .up-sell-card { border: 2px solid #dc2626; background: #fef2f2; }
    .up-hedge-card { border: 2px solid #2563eb; background: #eff6ff; }
    .up-badge { display: inline-block; padding: 4px 12px; border-radius: 6px; font-size: 13px; font-weight: 800; color: #ffffff; }
    .bg-green { background: #059669; }
    .bg-red { background: #dc2626; }
    .bg-amber { background: #d97706; }
    .bg-blue { background: #2563eb; }
    .up-grid4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; padding: 10px 0 4px 0; }
    .up-lbl { font-size: 12px; color: #6b7280; margin-bottom: 2px; font-weight: 600; }
    .up-val { font-size: 16px; font-weight: 800; color: #111827; }
    .up-table-wrap { overflow-x: auto; border: 1px solid #e5e7eb; border-radius: 10px; margin-bottom: 12px; }
    table.up-clean-table { width: 100%; border-collapse: collapse; font-size: 14px; text-align: left; }
    table.up-clean-table thead th { background: #f9fafb; color: #374151; font-weight: 800; padding: 11px 12px; border-bottom: 1px solid #e5e7eb; white-space: nowrap; }
    table.up-clean-table tbody td { padding: 10px 12px; border-bottom: 1px solid #f3f4f6; color: #111827; white-space: nowrap; font-weight: 500; }
    table.up-clean-table tbody tr:hover { background: #f9fafb; }
    table.up-depth { width: 100%; border-collapse: collapse; font-size: 14px; margin-top: 8px; }
    table.up-depth th { color: #6b7280; font-weight: 700; padding: 8px; border-bottom: 1px solid #e5e7eb; font-size: 13px; }
    table.up-depth td { padding: 9px 8px; border-bottom: 1px solid #f8fafc; }
    .bid-bar { background: linear-gradient(to left, #d1fae5 var(--w), transparent var(--w)); color: #065f46; font-weight: 700; }
    .ask-bar { background: linear-gradient(to right, #fee2e2 var(--w), transparent var(--w)); color: #991b1b; font-weight: 700; }

    /* Light-theme Derivatives Option Chain Table (matching uploaded screenshot) */
    .oc-wrap { overflow-x: auto; border: 1px solid #e5e7eb; border-radius: 12px; background: #ffffff; margin-top: 8px; }
    table.oc-table { width: 100%; border-collapse: collapse; font-size: 13.5px; text-align: center; }
    table.oc-table thead th {
        background: #f3f4f6; color: #374151; font-weight: 700; font-size: 12px;
        padding: 10px 6px; border-bottom: 1px solid #e5e7eb; letter-spacing: 0.2px;
    }
    table.oc-table tbody td {
        padding: 9px 6px; border-bottom: 1px solid #f1f5f9; vertical-align: middle;
    }
    table.oc-table tbody td.oc-strike {
        background: #f8fafc; font-weight: 800; color: #111827; border-left: 1px solid #e5e7eb; border-right: 1px solid #e5e7eb;
    }
    table.oc-table tbody tr.oc-atm td {
        background: #ede9fe !important;
        border-top: 1.5px solid #8b5cf6;
        border-bottom: 1.5px solid #8b5cf6;
    }
    table.oc-table tbody tr.oc-atm td.oc-strike {
        background: #ddd6fe !important; color: #4c1d95;
    }
    .oc-main { font-weight: 700; color: #111827; font-size: 13.5px; line-height: 1.25; }
    .oc-sub-g { font-size: 11.5px; font-weight: 600; color: #059669; }
    .oc-sub-r { font-size: 11.5px; font-weight: 600; color: #dc2626; }
    .oc-sub-n { font-size: 11.5px; font-weight: 600; color: #6b7280; }

    .stButton > button {
        border-radius: 10px; border: 1px solid #d1d5db; background: #ffffff; color: #111827;
        font-weight: 700; font-size: 14px; padding: 8px 12px; min-height: 44px;
    }
    .stButton > button:hover { border-color: #5b21b6; color: #5b21b6; }
    .stTabs [data-baseweb="tab-list"] { gap: 18px; border-bottom: 1px solid #e5e7eb; }
    .stTabs [data-baseweb="tab"] { font-weight: 700; font-size: 15px; color: #6b7280; padding: 10px 4px; }
    .stTabs [aria-selected="true"] { color: #5b21b6 !important; border-bottom: 3px solid #5b21b6 !important; }
    div[data-testid="stHorizontalBlock"]:has(.one-row-bar) {
        flex-direction: row !important;
        flex-wrap: nowrap !important;
        align-items: center !important;
        gap: 6px !important;
    }
    footer { visibility: hidden; height: 0px; }
    @media (max-width: 640px) {
        .up-grid4 { grid-template-columns: repeat(2, 1fr); }
        .block-container {
            padding-top: 2.3rem !important;
            padding-bottom: 0.4rem !important;
            padding-left: 0.35rem !important;
            padding-right: 0.35rem !important;
        }
        div[data-testid="stHorizontalBlock"]:has(.one-row-bar) {
            flex-direction: row !important;
            flex-wrap: nowrap !important;
            align-items: center !important;
            gap: 4px !important;
        }
        div[data-testid="stHorizontalBlock"]:has(.one-row-bar) > div[data-testid="stColumn"] {
            width: auto !important;
            flex: 1 1 auto !important;
            min-width: 0 !important;
        }
        div[data-testid="stHorizontalBlock"]:has(.one-row-bar) label p { font-size: 12px !important; white-space: nowrap !important; }
        div[data-testid="stHorizontalBlock"]:has(.one-row-bar) [data-baseweb="select"] { font-size: 12px !important; }
        table.oc-table { font-size: 12px; }
        .oc-main { font-size: 12.5px; }
    }
</style>
""", unsafe_allow_html=True)

if not TOKEN:
    st.error("`.streamlit/secrets.toml` / Streamlit Cloud Secrets-la `UPSTOX_ANALYTICS_TOKEN` podunga.")
    st.stop()

HEADERS = {"Accept": "application/json", "Authorization": f"Bearer {TOKEN}"}

# ---------------- Upstox API Functions ----------------
@st.cache_data(ttl=21600, show_spinner=False)
def load_instruments():
    resp = requests.get(INSTRUMENTS_URL, timeout=30)
    resp.raise_for_status()
    data = json.loads(gzip.decompress(resp.content).decode("utf-8"))
    eq_map, fno_syms, expiries, lot_map, fut_map = {}, set(), {}, {}, {}
    today_str = datetime.now(IST).strftime("%Y-%m-%d")

    for item in data:
        seg, itype = item.get("segment"), item.get("instrument_type")
        if seg == "NSE_EQ" and itype == "EQ":
            sym = item.get("trading_symbol", "").upper()
            if sym and item.get("instrument_key"):
                eq_map[sym] = item["instrument_key"]
        elif seg == "NSE_FO" and itype in ("FUT", "CE", "PE"):
            ukey = item.get("underlying_key")
            usym = item.get("underlying_symbol", "").upper()
            exp_ms = item.get("expiry")
            ls = item.get("lot_size")
            if usym:
                fno_syms.add(usym)
                if ls and usym not in lot_map:
                    lot_map[usym] = int(ls)
            if exp_ms:
                exp_dt = datetime.fromtimestamp(exp_ms / 1000, tz=IST).strftime("%Y-%m-%d")
                if exp_dt >= today_str:
                    if itype in ("CE", "PE") and ukey:
                        expiries.setdefault(ukey, set()).add(exp_dt)
                    elif itype == "FUT" and usym and item.get("instrument_key"):
                        fut_map.setdefault(usym, []).append({
                            "expiry": exp_dt,
                            "instrument_key": item["instrument_key"],
                            "trading_symbol": item.get("trading_symbol", f"{usym} FUT"),
                        })

    exp_sorted = {k: sorted(v) for k, v in expiries.items()}
    # Sort futures by nearest expiry
    for usym in fut_map:
        fut_map[usym].sort(key=lambda x: x["expiry"])

    watchlist = [
        {"name": "NIFTY 50", "symbol": "NIFTY", "instrument_key": "NSE_INDEX|Nifty 50", "is_index": True, "lot_size": lot_map.get("NIFTY", 75)},
        {"name": "BANK NIFTY", "symbol": "BANKNIFTY", "instrument_key": "NSE_INDEX|Nifty Bank", "is_index": True, "lot_size": lot_map.get("BANKNIFTY", 30)},
    ]
    for sym in sorted(fno_syms):
        if sym in eq_map:
            watchlist.append({"name": sym, "symbol": sym, "instrument_key": eq_map[sym], "is_index": False, "lot_size": lot_map.get(sym, 1)})
    return watchlist, eq_map, exp_sorted, lot_map, fut_map

def get_base_symbol(sym: str) -> str:
    s = sym.upper().replace("FUTURE", "").replace("FUTURES", "").replace("FUT", "").strip()
    if s in ("NIFTY 50", "NIFTY50", "NIFTY"):
        return "NIFTY"
    if s in ("BANK NIFTY", "BANKNIFTY"):
        return "BANKNIFTY"
    return s.split()[0] if s else s

def get_spot_info(base_sym: str, eq_map: dict):
    if base_sym == "NIFTY":
        return "NIFTY 50", "NSE_INDEX|Nifty 50"
    if base_sym == "BANKNIFTY":
        return "BANK NIFTY", "NSE_INDEX|Nifty Bank"
    if base_sym in eq_map:
        return base_sym, eq_map[base_sym]
    return base_sym, ""

def get_nearest_future(base_sym: str, fut_map: dict):
    flist = fut_map.get(base_sym, [])
    return flist[0] if flist else None

@st.cache_data(ttl=3, show_spinner=False)
def _fetch_live_quotes_cached(keys_tuple: tuple[str, ...]) -> dict:
    out = {}
    for i in range(0, len(keys_tuple), 100):
        batch = list(keys_tuple[i:i + 100])
        try:
            r = requests.get(
                f"{BASE_URL}/v2/market-quote/quotes",
                headers=HEADERS,
                params={"instrument_key": ",".join(batch)},
                timeout=15,
            )
            if r.status_code != 200:
                continue
            for _, q in (r.json().get("data") or {}).items():
                ikey = q.get("instrument_token")
                if not ikey:
                    continue
                ltp = float(q.get("last_price") or 0)
                ohlc = q.get("ohlc") or {}
                prev_c = float(ohlc.get("close") or 0)
                if ltp <= 0 and prev_c > 0:
                    ltp = prev_c
                net_chg = float(q.get("net_change") if q.get("net_change") is not None else (ltp - prev_c if prev_c else 0))
                chg_pct = (net_chg / prev_c * 100.0) if prev_c > 0 else 0.0
                depth = q.get("depth") or {}
                out[ikey] = {
                    "ltp": ltp, "open": float(ohlc.get("open") or 0),
                    "high": float(ohlc.get("high") or 0), "low": float(ohlc.get("low") or 0),
                    "prev_close": prev_c, "net_chg": net_chg, "chg_pct": chg_pct,
                    "volume": int(q.get("volume") or 0),
                    "buy_depth": depth.get("buy") or [],
                    "sell_depth": depth.get("sell") or [],
                }
        except Exception:
            continue
    return out

def fetch_live_quotes(instrument_keys: list[str]) -> dict:
    if not instrument_keys:
        return {}
    fresh = _fetch_live_quotes_cached(tuple(sorted(set(instrument_keys))))
    if fresh:
        st.session_state.last_quotes.update(fresh)
    return {k: fresh.get(k) or st.session_state.last_quotes.get(k, {}) for k in instrument_keys}

@st.cache_data(ttl=120, show_spinner=False)
def fetch_candles_v3(instrument_key: str, unit: str, interval: int, from_date: str, to_date: str) -> pd.DataFrame:
    ek = quote(instrument_key, safe="")
    url = f"{BASE_URL}/v3/historical-candle/{ek}/{unit}/{interval}/{to_date}/{from_date}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return pd.DataFrame()
        candles = r.json().get("data", {}).get("candles", [])
        if not candles:
            return pd.DataFrame()
        df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
        df["timestamp"] = pd.to_datetime(df["timestamp"]).dt.tz_convert(IST)
        df = df.sort_values("timestamp").reset_index(drop=True)
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.dropna(subset=["open", "high", "low", "close"])
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=30, show_spinner=False)
def fetch_intraday_v3(instrument_key: str, unit: str, interval: int) -> pd.DataFrame:
    ek = quote(instrument_key, safe="")
    url = f"{BASE_URL}/v3/historical-candle/intraday/{ek}/{unit}/{interval}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return pd.DataFrame()
        candles = r.json().get("data", {}).get("candles", [])
        if not candles:
            return pd.DataFrame()
        df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
        df["timestamp"] = pd.to_datetime(df["timestamp"]).dt.tz_convert(IST)
        df = df.sort_values("timestamp").reset_index(drop=True)
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.dropna(subset=["open", "high", "low", "close"])
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=5, show_spinner=False)
def fetch_option_chain_full(instrument_key: str, expiry: str) -> list:
    try:
        r = requests.get(
            f"{BASE_URL}/v2/option/chain",
            headers=HEADERS,
            params={"instrument_key": instrument_key, "expiry_date": expiry},
            timeout=15,
        )
        if r.status_code != 200:
            return []
        return r.json().get("data", []) or []
    except Exception:
        return []

def find_atm_opposite_option(instrument_key: str, spot_price: float, side: str, expiries_map: dict):
    opt_type = "PE" if side.upper() == "BUY" else "CE"
    exp_list = expiries_map.get(instrument_key, [])
    if not exp_list:
        return opt_type, round(spot_price, 2), "", "", round(spot_price * 0.015, 2)
    expiry = exp_list[0]
    chain = fetch_option_chain_full(instrument_key, expiry)
    if not chain:
        return opt_type, round(spot_price, 2), "", expiry, round(spot_price * 0.015, 2)
    best = min(chain, key=lambda row: abs(float(row.get("strike_price") or 0) - spot_price))
    strike = float(best.get("strike_price") or spot_price)
    leg = (best.get("put_options") if opt_type == "PE" else best.get("call_options")) or {}
    opt_key = leg.get("instrument_key") or ""
    opt_ltp = float((leg.get("market_data") or {}).get("ltp") or 0)
    if opt_ltp <= 0:
        opt_ltp = round(spot_price * 0.015, 2)
    return opt_type, strike, opt_key, expiry, opt_ltp

# ---------------- Technical Helpers ----------------
def calc_cpr_pivots(high: float, low: float, close: float) -> dict:
    p = (high + low + close) / 3.0
    bc = (high + low) / 2.0
    tc = (p - bc) + p
    rng = high - low
    return {
        "TC": round(max(tc, bc), 2), "P": round(p, 2), "BC": round(min(tc, bc), 2),
        "R1": round((2 * p) - low, 2), "R2": round(p + rng, 2), "R3": round(p + 2 * rng, 2),
        "R4": round(p + 3 * rng, 2), "R5": round(p + 4 * rng, 2),
        "S1": round((2 * p) - high, 2), "S2": round(p - rng, 2), "S3": round(p - 2 * rng, 2),
        "S4": round(p - 3 * rng, 2), "S5": round(p - 4 * rng, 2),
    }

def calc_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    ag = delta.clip(lower=0).ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    al = (-delta.clip(upper=0)).ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    return 100 - (100 / (1 + (ag / al.replace(0, float("nan")))))

def last_completed_bar(df: pd.DataFrame, period_type: str):
    if df.empty:
        return None
    now = datetime.now(IST)
    if period_type == "day":
        c = df[df["timestamp"].dt.date < now.date()]
    elif period_type == "week":
        cy, cw = now.isocalendar().year, now.isocalendar().week
        c = df[(df["timestamp"].dt.isocalendar().year < cy) | ((df["timestamp"].dt.isocalendar().year == cy) & (df["timestamp"].dt.isocalendar().week < cw))]
    else:
        c = df[(df["timestamp"].dt.year < now.year) | ((df["timestamp"].dt.year == now.year) & (df["timestamp"].dt.month < now.month))]
    return None if c.empty else c.iloc[-1]

def find_meeting_points_3tf(m_piv: dict | None, w_piv: dict | None, d_piv: dict | None, min_match: float = 90.0) -> list[dict]:
    pairs = []
    if m_piv and w_piv:
        pairs.append(("M", m_piv, "W", w_piv))
    if w_piv and d_piv:
        pairs.append(("W", w_piv, "D", d_piv))
    if m_piv and d_piv:
        pairs.append(("M", m_piv, "D", d_piv))

    matches = []
    for side, names in [("RES", ["R1", "R2", "R3", "R4", "R5"]), ("SUP", ["S1", "S2", "S3", "S4", "S5"])]:
        for t1, p1, t2, p2 in pairs:
            for n1 in names:
                for n2 in names:
                    v1, v2 = p1[n1], p2[n2]
                    if v1 <= 0:
                        continue
                    match_pct = 100.0 - (abs(v1 - v2) / v1 * 100.0 * 20.0)
                    if match_pct >= min_match:
                        avg_lvl = round((v1 + v2) / 2, 2)
                        label = f"{t1}-{n1} ≈ {t2}-{n2}"
                        third_tf = {"M", "W", "D"} - {t1, t2}
                        if third_tf:
                            t3 = list(third_tf)[0]
                            p3 = m_piv if t3 == "M" else (w_piv if t3 == "W" else d_piv)
                            if p3:
                                for n3 in names:
                                    v3 = p3[n3]
                                    m3 = 100.0 - (abs(avg_lvl - v3) / avg_lvl * 100.0 * 20.0)
                                    if m3 >= min_match:
                                        label = f"★ {t1}-{n1} ≈ {t2}-{n2} ≈ {t3}-{n3}"
                                        avg_lvl = round((v1 + v2 + v3) / 3, 2)
                                        match_pct = round(max(match_pct, m3), 2)
                                        break
                        matches.append({"side": side, "label": label, "level": avg_lvl, "match_pct": round(match_pct, 2)})

    seen, uniq = set(), []
    matches.sort(key=lambda x: (x["label"].startswith("★"), x["match_pct"]), reverse=True)
    for m in matches:
        key = (m["side"], round(m["level"], 1))
        if key not in seen:
            seen.add(key)
            uniq.append(m)
    return uniq

def evaluate_live_side(bar: pd.Series, live_ltp: float, avg_vol_20: float, is_index: bool, side: str, level: float, tol_pct: float = 0.5):
    o = float(bar["open"])
    h = max(float(bar["high"]), live_ltp) if live_ltp > 0 else float(bar["high"])
    l = min(float(bar["low"]), live_ltp) if live_ltp > 0 else float(bar["low"])
    c = live_ltp if live_ltp > 0 else float(bar["close"])
    v = float(bar["volume"])
    if level <= 0:
        return "WAIT", False, False
    vol_ok = True if is_index else (avg_vol_20 > 0 and v >= 1.5 * avg_vol_20)
    if side == "RES":
        touched = h >= level * (1 - tol_pct / 100)
        if touched and (c < o) and (c < level) and vol_ok:
            return "SELL NOW", True, vol_ok
        if touched and (c < o) and (c < level):
            return "SELL (Low Vol)", False, vol_ok
        return "WAIT", False, vol_ok
    else:
        touched = l <= level * (1 + tol_pct / 100)
        if touched and (c > o) and (c > level) and vol_ok:
            return "BUY NOW", True, vol_ok
        if touched and (c > o) and (c > level):
            return "BUY (Low Vol)", False, vol_ok
        return "WAIT", False, vol_ok

def open_stock_detail(sym: str, ikey: str, is_future: bool = False):
    st.session_state.selected_sym = sym
    st.session_state.selected_key = ikey
    st.session_state.detail_is_future = is_future
    if not is_future:
        st.session_state.spot_return_sym = sym
        st.session_state.spot_return_key = ikey
    st.session_state.view_mode = "detail"
    st.rerun(scope="app")

def go_home():
    st.session_state.view_mode = "home"
    st.session_state.detail_is_future = False
    st.rerun(scope="app")

# ---------------- AUTO HEDGE & EXIT ENGINE ----------------
def run_auto_exit_and_hedge_check(expiries_map: dict):
    trades = load_paper_trades()
    active_trades = [t for t in trades if t["status"] in ("OPEN", "HEDGED")]
    if not active_trades:
        return

    keys = list({t["instrument_key"] for t in active_trades} | {t["hedge_key"] for t in active_trades if t.get("hedge_key")})
    live_map = fetch_live_quotes(keys)

    for t in active_trades:
        q = live_map.get(t["instrument_key"], {})
        cmp = float(q.get("ltp") or 0)
        if cmp <= 0:
            continue
        side, sl, tp = t["side"], t["sl"], t["target"]

        if t["status"] == "OPEN":
            if (side == "BUY" and cmp >= tp) or (side == "SELL" and cmp <= tp):
                close_paper_trade(t["id"], cmp, "TARGET HIT")
            elif (side == "BUY" and cmp <= sl) or (side == "SELL" and cmp >= sl):
                h_type, h_strike, h_key, h_exp, h_ltp = find_atm_opposite_option(
                    t["instrument_key"], cmp, side, expiries_map
                )
                activate_hedge(t["id"], h_type, h_strike, h_key, h_exp, h_ltp)

        elif t["status"] == "HEDGED":
            fut_pnl = ((cmp - t["entry"]) if side == "BUY" else (t["entry"] - cmp)) * t["qty"]
            hq = live_map.get(t.get("hedge_key", ""), {})
            h_cmp = float(hq.get("ltp") or 0)
            if h_cmp <= 0:
                if t.get("hedge_type") == "PE":
                    intrinsic = max(0.0, float(t.get("hedge_strike", cmp)) - cmp)
                else:
                    intrinsic = max(0.0, cmp - float(t.get("hedge_strike", cmp)))
                h_cmp = max(float(t.get("hedge_entry", 0.0)), intrinsic)
            h_pnl = (h_cmp - float(t.get("hedge_entry", 0.0))) * t["qty"]
            if fut_pnl + h_pnl > 0:
                close_paper_trade(t["id"], cmp, "HEDGE PROFIT EXIT", hedge_exit_price=h_cmp)

# ---------------- AUTO ENTRY ENGINE ----------------
def run_auto_paper_engine(lot_map: dict):
    saved = load_daily_scan()
    pool, seen = [], set()
    for item in saved.get("nifty50", []) + saved.get("overall", []) + saved.get("near_mp", []):
        if item["symbol"] not in seen:
            pool.append(item)
            seen.add(item["symbol"])
    if not pool:
        return

    keys = [x["instrument_key"] for x in pool]
    live_map = fetch_live_quotes(keys)
    today = datetime.now(IST).date()
    to_str = today.strftime("%Y-%m-%d")
    open_syms = {t["symbol"] for t in load_paper_trades() if t["status"] in ("OPEN", "HEDGED")}

    for item in pool:
        sym = item["symbol"]
        if sym in open_syms:
            continue
        ikey = item["instrument_key"]
        is_idx = bool(item.get("is_index", False))
        ltp = float(live_map.get(ikey, {}).get("ltp") or 0)
        if ltp <= 0:
            continue

        df_m = fetch_candles_v3(ikey, "months", 1, (today - timedelta(days=180)).strftime("%Y-%m-%d"), to_str)
        df_w = fetch_candles_v3(ikey, "weeks", 1, (today - timedelta(days=90)).strftime("%Y-%m-%d"), to_str)
        df_d = fetch_candles_v3(ikey, "days", 1, (today - timedelta(days=20)).strftime("%Y-%m-%d"), to_str)
        df_h = fetch_candles_v3(ikey, "hours", 1, (today - timedelta(days=12)).strftime("%Y-%m-%d"), to_str)
        df_hi = fetch_intraday_v3(ikey, "hours", 1)
        if not df_hi.empty:
            df_h = pd.concat([df_h, df_hi]).drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)

        lm, lw, ld = last_completed_bar(df_m, "month"), last_completed_bar(df_w, "week"), last_completed_bar(df_d, "day")
        if len(df_h) < 22 or (lm is None and lw is None and ld is None):
            continue

        m_piv = calc_cpr_pivots(lm["high"], lm["low"], lm["close"]) if lm is not None else None
        w_piv = calc_cpr_pivots(lw["high"], lw["low"], lw["close"]) if lw is not None else None
        d_piv = calc_cpr_pivots(ld["high"], ld["low"], ld["close"]) if ld is not None else None
        mps = find_meeting_points_3tf(m_piv, w_piv, d_piv, 90.0)
        avg_v = float(df_h["volume"].iloc[-21:-1].mean())
        last_h = df_h.iloc[-1]
        lot_sz = int(item.get("lot_size") or lot_map.get(sym, 1))

        sup_mps = [m for m in mps if m["side"] == "SUP"]
        res_mps = [m for m in mps if m["side"] == "RES"]

        if sup_mps:
            buy_mp = min(sup_mps, key=lambda x: abs(x["level"] - ltp))
            b_sig, b_ok, _ = evaluate_live_side(last_h, ltp, avg_v, is_idx, "SUP", buy_mp["level"])
            if b_ok and b_sig == "BUY NOW":
                sl_p = round(buy_mp["level"] * 0.992, 2)
                risk = max(ltp - sl_p, ltp * 0.005)
                add_paper_trade(sym, ikey, "BUY", lot_sz, ltp, sl_p, round(ltp + risk * 2.0, 2), note=f"Auto {buy_mp['label']}")
                open_syms.add(sym)
                continue

        if res_mps:
            sell_mp = min(res_mps, key=lambda x: abs(x["level"] - ltp))
            s_sig, s_ok, _ = evaluate_live_side(last_h, ltp, avg_v, is_idx, "RES", sell_mp["level"])
            if s_ok and s_sig == "SELL NOW":
                sl_p = round(sell_mp["level"] * 1.008, 2)
                risk = max(sl_p - ltp, ltp * 0.005)
                add_paper_trade(sym, ikey, "SELL", lot_sz, ltp, sl_p, round(ltp - risk * 2.0, 2), note=f"Auto {sell_mp['label']}")
                open_syms.add(sym)

# ---------------- Live Fragments ----------------
@st.fragment(run_every=REFRESH_SEC)
def live_top_indices(lot_map: dict, expiries_map: dict):
    if MARKET_LIVE:
        run_auto_exit_and_hedge_check(expiries_map)
        run_auto_paper_engine(lot_map)
    idx_q = fetch_live_quotes(["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank"])
    nq = idx_q.get("NSE_INDEX|Nifty 50", {})
    bq = idx_q.get("NSE_INDEX|Nifty Bank", {})
    pill_cls = "pill-live" if MARKET_LIVE else "pill-off"
    st.markdown(f"<span class='status-pill {pill_cls}'>{'●' if MARKET_LIVE else '■'} {MARKET_STATUS_TEXT}</span>", unsafe_allow_html=True)

    ic1, ic2 = st.columns(2)
    with ic1:
        st.markdown("<span class='one-row-bar'></span>", unsafe_allow_html=True)
        if st.button(f"NIFTY 50\n{nq.get('ltp', 0):,.2f}  ({nq.get('chg_pct', 0):+.2f}%)", key="top_btn_nifty", width="stretch"):
            open_stock_detail("NIFTY 50", "NSE_INDEX|Nifty 50", is_future=False)
    with ic2:
        if st.button(f"BANK NIFTY\n{bq.get('ltp', 0):,.2f}  ({bq.get('chg_pct', 0):+.2f}%)", key="top_btn_bnifty", width="stretch"):
            open_stock_detail("BANK NIFTY", "NSE_INDEX|Nifty Bank", is_future=False)

@st.fragment(run_every=REFRESH_SEC)
def live_detail_header(sym: str, ikey: str):
    q = fetch_live_quotes([ikey]).get(ikey, {})
    ltp = q.get("ltp", 0.0)
    nc, cp = q.get("net_chg", 0.0), q.get("chg_pct", 0.0)
    c_col = "up-green" if nc >= 0 else "up-red"
    tag = "NSE FUT" if ikey.startswith("NSE_FO|") else "NSE SPOT"
    st.markdown(f"""
    <div style="display:flex;justify-content:space-between;align-items:center;padding:4px 0;">
        <div>
            <span style="font-size:21px;font-weight:800;">{sym}</span>
            &nbsp;<span style="background:#f3f4f6;padding:3px 8px;border-radius:5px;font-size:11.5px;font-weight:700;color:#374151;">{tag}</span>
        </div>
        <div style="text-align:right;">
            <div class="{c_col}" style="font-size:20px;font-weight:800;">{ltp:,.2f}</div>
            <div class="{c_col}" style="font-size:13px;font-weight:700;">{nc:+.2f} ({cp:+.2f}%)</div>
        </div>
    </div>
    """, unsafe_allow_html=True)

@st.fragment(run_every=REFRESH_SEC)
def live_summary_buy_sell_panel(sym: str, ikey: str, is_idx: bool, lot_size: int, w_piv: dict | None, mps: list, last_h: pd.Series, avg_v: float, rsi_val: float):
    q = fetch_live_quotes([ikey]).get(ikey, {})
    ltp = q.get("ltp", float(last_h["close"]))
    vol_ratio = round(float(last_h["volume"]) / avg_v, 2) if (not is_idx and avg_v > 0) else None
    vol_str = "Index (skip)" if vol_ratio is None else f"{vol_ratio}x (need ≥1.5x)"

    sup_mps = [m for m in mps if m["side"] == "SUP"]
    res_mps = [m for m in mps if m["side"] == "RES"]

    if sup_mps:
        buy_mp = min(sup_mps, key=lambda x: abs(x["level"] - ltp))
    elif w_piv:
        sk, sv = min([(k, w_piv[k]) for k in ["S1", "S2", "S3", "S4", "S5"]], key=lambda x: abs(x[1] - ltp))
        buy_mp = {"side": "SUP", "label": f"Week {sk}", "level": sv, "match_pct": 0.0}
    else:
        buy_mp = {"side": "SUP", "label": "No Level", "level": 0.0, "match_pct": 0.0}

    if res_mps:
        sell_mp = min(res_mps, key=lambda x: abs(x["level"] - ltp))
    elif w_piv:
        rk, rv = min([(k, w_piv[k]) for k in ["R1", "R2", "R3", "R4", "R5"]], key=lambda x: abs(x[1] - ltp))
        sell_mp = {"side": "RES", "label": f"Week {rk}", "level": rv, "match_pct": 0.0}
    else:
        sell_mp = {"side": "RES", "label": "No Level", "level": 0.0, "match_pct": 0.0}

    buy_sig, buy_ok, _ = evaluate_live_side(last_h, ltp, avg_v, is_idx, "SUP", buy_mp["level"])
    sell_sig, sell_ok, _ = evaluate_live_side(last_h, ltp, avg_v, is_idx, "RES", sell_mp["level"])

    if MARKET_LIVE and buy_ok and buy_sig == "BUY NOW":
        sl_p = round(buy_mp["level"] * 0.992, 2)
        risk = max(ltp - sl_p, ltp * 0.005)
        add_paper_trade(sym, ikey, "BUY", lot_size, ltp, sl_p, round(ltp + risk * 2.0, 2), note=f"Auto {buy_mp['label']}")
    elif MARKET_LIVE and sell_ok and sell_sig == "SELL NOW":
        sl_p = round(sell_mp["level"] * 1.008, 2)
        risk = max(sl_p - ltp, ltp * 0.005)
        add_paper_trade(sym, ikey, "SELL", lot_size, ltp, sl_p, round(ltp - risk * 2.0, 2), note=f"Auto {sell_mp['label']}")

    buy_card_cls = "up-buy-card" if "BUY" in buy_sig else "up-card"
    buy_badge_cls = "bg-green" if buy_ok else "bg-amber"
    sell_card_cls = "up-sell-card" if "SELL" in sell_sig else "up-card"
    sell_badge_cls = "bg-red" if sell_ok else "bg-amber"

    st.markdown(f"""
    <div style="font-size:14px;color:#374151;margin-bottom:8px;">
        LTP: <b>₹{ltp:,.2f}</b> &nbsp;|&nbsp; Lot Size: <b>{lot_size}</b> &nbsp;|&nbsp; RSI(14): <b>{rsi_val}</b> &nbsp;|&nbsp; Vol: <b>{vol_str}</b>
    </div>
    """, unsafe_allow_html=True)

    c_buy, c_sell = st.columns(2)
    with c_buy:
        match_txt = f"{buy_mp['match_pct']}%" if buy_mp["match_pct"] > 0 else "Pivot"
        st.markdown(f"""
        <div class="up-card {buy_card_cls}">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                <span style="font-size:17px;font-weight:800;color:#065f46;">BUY Setup ↗</span>
                <span class="up-badge {buy_badge_cls}">{buy_sig}</span>
            </div>
            <div class="up-lbl">Support ({match_txt})</div>
            <div class="up-val">{buy_mp['label']} — ₹{buy_mp['level']:,.2f}</div>
        </div>
        """, unsafe_allow_html=True)

    with c_sell:
        match_txt = f"{sell_mp['match_pct']}%" if sell_mp["match_pct"] > 0 else "Pivot"
        st.markdown(f"""
        <div class="up-card {sell_card_cls}">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                <span style="font-size:17px;font-weight:800;color:#991b1b;">SELL Setup ↘</span>
                <span class="up-badge {sell_badge_cls}">{sell_sig}</span>
            </div>
            <div class="up-lbl">Resistance ({match_txt})</div>
            <div class="up-val">{sell_mp['label']} — ₹{sell_mp['level']:,.2f}</div>
        </div>
        """, unsafe_allow_html=True)

@st.fragment(run_every=REFRESH_SEC)
def live_watchlist_panel(display_list: list, key_prefix: str = "wl"):
    live_map = fetch_live_quotes([w["instrument_key"] for w in display_list])
    for w in display_list:
        q = live_map.get(w["instrument_key"], {})
        ltp = q.get("ltp", 0.0)
        nc, cp = q.get("net_chg", 0.0), q.get("chg_pct", 0.0)
        c_col = "up-green" if nc >= 0 else "up-red"
        rc1, rc2 = st.columns([3.5, 2])
        with rc1:
            if st.button(f"{w['name']}  •  NSE FUT", key=f"{key_prefix}_{w['symbol']}", width="stretch"):
                open_stock_detail(w["name"], w["instrument_key"], is_future=False)
        with rc2:
            st.markdown(f"<div class='up-ltp {c_col}'>{ltp:,.2f}</div><div class='up-chg {c_col}'>{nc:+.2f} ({cp:+.2f}%)</div>", unsafe_allow_html=True)

@st.fragment(run_every=REFRESH_SEC)
def live_market_depth(ikey: str):
    q = fetch_live_quotes([ikey]).get(ikey, {})
    st.markdown("#### Today's Market")
    st.markdown(f"""
    <div class="up-grid4">
        <div><div class="up-lbl">Open</div><div class="up-val">{q.get('open', 0):,.2f}</div></div>
        <div><div class="up-lbl">High</div><div class="up-val">{q.get('high', 0):,.2f}</div></div>
        <div><div class="up-lbl">Low</div><div class="up-val">{q.get('low', 0):,.2f}</div></div>
        <div><div class="up-lbl">Prev. close</div><div class="up-val">{q.get('prev_close', 0):,.2f}</div></div>
    </div>
    """, unsafe_allow_html=True)
    st.markdown("#### Market Depth (Live Bid / Ask)")
    buys, sells = q.get("buy_depth", []), q.get("sell_depth", [])
    if not buys and not sells:
        st.info("Indha Index/Stock-ku Bid/Ask market depth illa.")
    else:
        max_q = max([int(x.get("quantity") or 0) for x in buys + sells] + [1])
        rows_html = ""
        for i in range(5):
            b = buys[i] if i < len(buys) else {}
            s = sells[i] if i < len(sells) else {}
            bq, bp = int(b.get("quantity") or 0), float(b.get("price") or 0)
            sq, sp = int(s.get("quantity") or 0), float(s.get("price") or 0)
            bw, sw = int(bq / max_q * 100), int(sq / max_q * 100)
            rows_html += f"<tr><td class='bid-bar' style='--w:{bw}%'>{bq:,}</td><td style='text-align:right;font-weight:700;'>{bp:,.2f}</td><td style='text-align:left;font-weight:700;'>{sp:,.2f}</td><td class='ask-bar' style='--w:{sw}%;text-align:right;'>{sq:,}</td></tr>"
        st.markdown(f"<table class='up-depth'><thead><tr><th>Qty</th><th style='text-align:right;'>Bid</th><th>Ask</th><th style='text-align:right;'>Qty</th></tr></thead><tbody>{rows_html}</tbody></table>", unsafe_allow_html=True)

@st.fragment(run_every=REFRESH_SEC)
def live_chart_panel(sym: str, ikey: str, tf: str, show_cpr: bool = True, show_std_piv: bool = True, y_mode: str = "Spot + 2–3 Levels", y_pad_pct: float = 0.0):
    q = fetch_live_quotes([ikey]).get(ikey, {})
    ltp = q.get("ltp", 0.0)
    net_chg = q.get("net_chg", 0.0)
    chg_pct = q.get("chg_pct", 0.0)
    badge_col = "#089981" if net_chg >= 0 else "#f23645"

    now_ist = datetime.now(IST)
    countdown_str = ""
    tf_label = tf.replace(" min", "").replace(" hour", "h").replace(" day", "D").replace(" week", "W")
    if MARKET_LIVE and "min" in tf:
        iv_m = int(tf.split()[0])
        rem_sec = (iv_m * 60) - ((now_ist.minute % iv_m) * 60 + now_ist.second)
        countdown_str = f"<br>{rem_sec // 60:02d}:{rem_sec % 60:02d}"
    elif MARKET_LIVE and tf == "1 hour":
        rem_sec = 3600 - (now_ist.minute * 60 + now_ist.second)
        countdown_str = f"<br>{rem_sec // 60:02d}:{rem_sec % 60:02d}"

    today = now_ist.date()
    to_str = today.strftime("%Y-%m-%d")
    if tf in ("1 min", "5 min", "15 min", "30 min"):
        iv = int(tf.split()[0])
        df_c = fetch_candles_v3(ikey, "minutes", iv, (today - timedelta(days=7)).strftime("%Y-%m-%d"), to_str)
        df_l = fetch_intraday_v3(ikey, "minutes", iv)
        if not df_l.empty:
            df_c = pd.concat([df_c, df_l]).drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        ds = sorted(df_c["timestamp"].dt.date.unique()) if not df_c.empty else []
        if len(ds) >= 2:
            df_c = df_c[df_c["timestamp"].dt.date >= ds[-2]]
        lvl_b = last_completed_bar(fetch_candles_v3(ikey, "days", 1, (today - timedelta(days=15)).strftime("%Y-%m-%d"), to_str), "day")
    elif tf == "1 hour":
        df_c = fetch_candles_v3(ikey, "hours", 1, (today - timedelta(days=20)).strftime("%Y-%m-%d"), to_str)
        df_l = fetch_intraday_v3(ikey, "hours", 1)
        if not df_l.empty:
            df_c = pd.concat([df_c, df_l]).drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        lvl_b = last_completed_bar(fetch_candles_v3(ikey, "weeks", 1, (today - timedelta(days=60)).strftime("%Y-%m-%d"), to_str), "week")
    elif tf == "1 day":
        df_c = fetch_candles_v3(ikey, "days", 1, (today - timedelta(days=70)).strftime("%Y-%m-%d"), to_str)
        lvl_b = last_completed_bar(fetch_candles_v3(ikey, "months", 1, (today - timedelta(days=180)).strftime("%Y-%m-%d"), to_str), "month")
    else:
        df_c = fetch_candles_v3(ikey, "weeks", 1, (today - timedelta(days=365)).strftime("%Y-%m-%d"), to_str)
        lvl_b = last_completed_bar(fetch_candles_v3(ikey, "months", 1, (today - timedelta(days=180)).strftime("%Y-%m-%d"), to_str), "month")

    if not df_c.empty and lvl_b is not None:
        if ltp > 0:
            last_idx = df_c.index[-1]
            df_c.at[last_idx, "close"] = ltp
            if ltp > df_c.at[last_idx, "high"]:
                df_c.at[last_idx, "high"] = ltp
            if ltp < df_c.at[last_idx, "low"]:
                df_c.at[last_idx, "low"] = ltp

        lvls = calc_cpr_pivots(lvl_b["high"], lvl_b["low"], lvl_b["close"])
        x_fmt = "%d %b %H:%M" if ("min" in tf or "hour" in tf) else "%d %b %Y"
        fig = go.Figure(data=[go.Candlestick(
            x=df_c["timestamp"].dt.strftime(x_fmt),
            open=df_c["open"], high=df_c["high"], low=df_c["low"], close=df_c["close"],
            increasing_line_color="#089981", decreasing_line_color="#f23645",
            increasing_fillcolor="#089981", decreasing_fillcolor="#f23645",
            name=sym
        )])

        if show_cpr:
            for name in ["TC", "P", "BC"]:
                val = lvls[name]
                fig.add_hline(
                    y=val, line_color="#1e3a8a",
                    line_dash="solid" if name == "P" else "dash",
                    line_width=1.4 if name == "P" else 1.1, opacity=0.9,
                    annotation_text=f" {name} {val:,.1f}",
                    annotation_position="top left",
                    annotation_font=dict(size=10, color="#1e3a8a"),
                )

        if show_std_piv:
            std_keys = ["R5", "R4", "R3", "R2", "R1", "S1", "S2", "S3", "S4", "S5"]
            if not show_cpr:
                std_keys.append("P")
            for name in std_keys:
                val = lvls[name]
                p_col = "#dc2626" if name.startswith("R") else ("#16a34a" if name.startswith("S") else "#1e3a8a")
                fig.add_hline(y=val, line_color=p_col, line_dash="solid", line_width=1.4, opacity=0.9)
                fig.add_annotation(
                    x=1.0, xref="paper", y=val, yref="y",
                    text=f"<b>{name} {val:,.2f}</b>",
                    showarrow=False, xanchor="left", yanchor="middle",
                    bgcolor=p_col, font=dict(color="white", size=9),
                    borderpad=2, align="left"
                )

        if ltp > 0:
            fig.add_hline(y=ltp, line_color=badge_col, line_dash="dot", line_width=1.3)
            fig.add_annotation(
                x=1.0, xref="paper", y=ltp, yref="y",
                text=f"<b>{ltp:,.2f}</b>{countdown_str}",
                showarrow=False, xanchor="left", yanchor="middle",
                bgcolor=badge_col, font=dict(color="white", size=11),
                borderpad=4, align="left"
            )

        fig.add_annotation(
            x=0.01, xref="paper", y=0.99, yref="paper",
            text=f"<b style='font-size:15px;color:#111827;'>{sym} · {tf_label} · NSE</b><br><span style='font-size:13px;color:{badge_col};'>{ltp:,.2f} {net_chg:+.2f} ({chg_pct:+.2f}%)</span>",
            showarrow=False, xanchor="left", yanchor="top",
            align="left", bgcolor="rgba(255,255,255,0.85)"
        )

        c_low, c_high = float(df_c["low"].min()), float(df_c["high"].max())
        spot = ltp if ltp > 0 else float(df_c["close"].iloc[-1])

        if y_mode == "Spot + 2–3 Levels":
            above = sorted([v for v in lvls.values() if v >= spot])
            below = sorted([v for v in lvls.values() if v <= spot], reverse=True)
            top_lvl = above[1] if len(above) >= 2 else (above[0] if above else c_high)
            bot_lvl = below[1] if len(below) >= 2 else (below[0] if below else c_low)
            y_range = [min(c_low, bot_lvl) * 0.998, max(c_high, top_lvl) * 1.002]
        elif y_mode == "Full (S5–R5)":
            y_range = [min(c_low, lvls["S5"]) * 0.998, max(c_high, lvls["R5"]) * 1.002]
        elif y_mode == "Custom Adjust":
            mid = (c_low + c_high) / 2.0
            half = max((c_high - c_low) / 2.0, (lvls["R5"] - lvls["S5"]) * 0.08)
            span = half * (1.0 + y_pad_pct / 100.0)
            y_range = [mid - span, mid + span]
        else:
            y_range = None

        fig.update_layout(
            template="plotly_white", xaxis_rangeslider_visible=False, dragmode="pan",
            height=640, margin=dict(l=4, r=86, t=8, b=16),
            yaxis=dict(side="right", showgrid=True, gridcolor="#f1f5f9", fixedrange=False, range=y_range),
            xaxis=dict(showgrid=True, gridcolor="#f1f5f9", fixedrange=False),
        )
        fig.update_xaxes(type="category", nticks=6)
        st.plotly_chart(fig, width="stretch", key=f"live_chart_{sym}_{tf}")
    else:
        st.info("Chart data illa.")

# ---------------- Load Instruments ----------------
with st.spinner("Upstox F&O & Index data load aagudhu..."):
    try:
        watchlist, eq_map, expiries_map, lot_map, fut_map = load_instruments()
    except Exception as e:
        st.error(f"Instruments Error: {e}")
        st.stop()

# =====================================================================
# VIEW 3: DERIVATIVES / OPTION CHAIN (LIGHT THEME — MATCHING SCREENSHOT)
# =====================================================================
if st.session_state.view_mode == "option_chain":
    base_sym = get_base_symbol(st.session_state.selected_sym)
    spot_name, spot_key = get_spot_info(base_sym, eq_map)
    fut_info = get_nearest_future(base_sym, fut_map)

    oc_h1, oc_h2 = st.columns([1.2, 4.8])
    with oc_h1:
        st.markdown("<span class='one-row-bar'></span>", unsafe_allow_html=True)
        if st.button("← Back", key="btn_oc_back", width="stretch"):
            st.session_state.view_mode = "detail"
            st.rerun(scope="app")
    with oc_h2:
        st.markdown("<div style='font-size:22px;font-weight:800;padding-top:6px;'>Derivatives</div>", unsafe_allow_html=True)

    tab_oc, tab_oi = st.tabs(["OPTION CHAIN", "OI ANALYSIS"])

    exp_list = expiries_map.get(spot_key, [])
    active_key = (fut_info["instrument_key"] if (st.session_state.oc_mode == "FUTURES" and fut_info) else spot_key)
    q_top = fetch_live_quotes([active_key]).get(active_key, {})
    top_ltp = float(q_top.get("ltp") or 0)
    top_nc = float(q_top.get("net_chg") or 0)
    top_cp = float(q_top.get("chg_pct") or 0)
    top_col = "up-green" if top_nc >= 0 else "up-red"

    # Search / Expiry / LTP row
    r1c1, r1c2, r1c3 = st.columns([2.1, 1.5, 1.6])
    with r1c1:
        st.markdown("<span class='one-row-bar'></span>", unsafe_allow_html=True)
        oc_search = st.text_input("Search", value=base_sym, label_visibility="collapsed", key="oc_search_box").strip().upper()
        if oc_search and oc_search != base_sym:
            new_base = get_base_symbol(oc_search)
            ns_name, ns_key = get_spot_info(new_base, eq_map)
            if ns_key:
                st.session_state.selected_sym = ns_name
                st.session_state.selected_key = ns_key
                st.session_state.spot_return_sym = ns_name
                st.session_state.spot_return_key = ns_key
                st.rerun(scope="app")
    with r1c2:
        if exp_list:
            exp_fmt = {e: datetime.strptime(e, "%Y-%m-%d").strftime("%d %b") for e in exp_list}
            sel_exp = st.selectbox("Expiry", exp_list, format_func=lambda x: exp_fmt[x], label_visibility="collapsed", key="oc_exp_sel")
        else:
            sel_exp = ""
            st.write("No Expiry")
    with r1c3:
        st.markdown(f"<div style='text-align:right;'><div style='font-size:18px;font-weight:800;'>{top_ltp:,.2f}</div><div class='{top_col}' style='font-size:12px;'>{top_nc:+.2f} ({top_cp:+.2f}%)</div></div>", unsafe_allow_html=True)

    # SPOT / FUTURES pills
    sc1, sc2, sc3 = st.columns([2.8, 1.1, 1.3])
    with sc2:
        st.markdown("<span class='one-row-bar'></span>", unsafe_allow_html=True)
        if st.button("SPOT", key="oc_btn_spot", type="primary" if st.session_state.oc_mode == "SPOT" else "secondary", width="stretch"):
            st.session_state.oc_mode = "SPOT"
            st.rerun(scope="app")
    with sc3:
        if st.button("FUTURES", key="oc_btn_fut", type="primary" if st.session_state.oc_mode == "FUTURES" else "secondary", width="stretch"):
            if fut_info:
                st.session_state.oc_mode = "FUTURES"
                st.rerun(scope="app")
            else:
                st.warning("Futures kidaikkala")

    chain = fetch_option_chain_full(spot_key, sel_exp) if sel_exp else []

    with tab_oc:
        filt = st.radio("Filter", ["Call", "Put", "Both"], index=2, horizontal=True, label_visibility="collapsed", key="oc_filter")
        if not chain:
            st.info("Indha stock/expiry-ku Option Chain data kidaikkala.")
        else:
            atm_idx = min(range(len(chain)), key=lambda i: abs(float(chain[i].get("strike_price") or 0) - top_ltp)) if top_ltp > 0 else len(chain) // 2
            if st.session_state.oc_show_all:
                show_rows = chain
            else:
                lo = max(0, atm_idx - 4)
                hi = min(len(chain), atm_idx + 5)
                show_rows = chain[lo:hi]

            def fmt_oi_lacs(val):
                return f"{float(val or 0) / 100000.0:.2f}"

            def fmt_chg(val):
                v = float(val or 0)
                cls = "oc-sub-g" if v > 0 else ("oc-sub-r" if v < 0 else "oc-sub-n")
                return f"<div class='{cls}'>{v:+.2f}</div>"

            def fmt_oi_chg(val):
                v = float(val or 0) / 100000.0
                cls = "oc-sub-n"
                return f"<div class='{cls}'>{v:+.2f}</div>"

            thead = "<tr>"
            if filt in ("Call", "Both"):
                thead += "<th>OI(Lacs)</th><th>LTP</th>"
            thead += "<th>STRIKE</th>"
            if filt in ("Put", "Both"):
                thead += "<th>LTP</th><th>OI(Lacs)</th>"
            thead += "</tr>"

            tbody = ""
            atm_strike = float(chain[atm_idx].get("strike_price") or 0)
            for row in show_rows:
                strike = float(row.get("strike_price") or 0)
                cmd = (row.get("call_options") or {}).get("market_data") or {}
                pmd = (row.get("put_options") or {}).get("market_data") or {}
                c_ltp = float(cmd.get("ltp") or 0)
                c_close = float(cmd.get("close_price") or c_ltp)
                c_chg = c_ltp - c_close
                c_oi = float(cmd.get("oi") or 0)
                c_prev_oi = float(cmd.get("prev_oi") or c_oi)
                c_oi_chg = c_oi - c_prev_oi

                p_ltp = float(pmd.get("ltp") or 0)
                p_close = float(pmd.get("close_price") or p_ltp)
                p_chg = p_ltp - p_close
                p_oi = float(pmd.get("oi") or 0)
                p_prev_oi = float(pmd.get("prev_oi") or p_oi)
                p_oi_chg = p_oi - p_prev_oi

                tr_cls = "oc-atm" if strike == atm_strike else ""
                tbody += f"<tr class='{tr_cls}'>"
                if filt in ("Call", "Both"):
                    tbody += f"<td><div class='oc-main'>{fmt_oi_lacs(c_oi)}</div>{fmt_oi_chg(c_oi_chg)}</td>"
                    tbody += f"<td><div class='oc-main'>{c_ltp:,.2f}</div>{fmt_chg(c_chg)}</td>"
                tbody += f"<td class='oc-strike'>{strike:,.1f}</td>"
                if filt in ("Put", "Both"):
                    tbody += f"<td><div class='oc-main'>{p_ltp:,.2f}</div>{fmt_chg(p_chg)}</td>"
                    tbody += f"<td><div class='oc-main'>{fmt_oi_lacs(p_oi)}</div>{fmt_oi_chg(p_oi_chg)}</td>"
                tbody += "</tr>"

            st.markdown(f"<div class='oc-wrap'><table class='oc-table'><thead>{thead}</thead><tbody>{tbody}</tbody></table></div>", unsafe_allow_html=True)

            bc1, bc2 = st.columns([3.2, 1.8])
            with bc2:
                btn_lbl = "SHOW ATM ONLY" if st.session_state.oc_show_all else "SHOW ALL"
                if st.button(btn_lbl, key="oc_toggle_all", width="stretch"):
                    st.session_state.oc_show_all = not st.session_state.oc_show_all
                    st.rerun(scope="app")

    with tab_oi:
        if not chain:
            st.info("OI Analysis data kidaikkala.")
        else:
            strikes = [float(r.get("strike_price") or 0) for r in chain]
            ce_oi_l = [float(((r.get("call_options") or {}).get("market_data") or {}).get("oi") or 0) / 100000.0 for r in chain]
            pe_oi_l = [float(((r.get("put_options") or {}).get("market_data") or {}).get("oi") or 0) / 100000.0 for r in chain]
            tot_ce = sum(ce_oi_l)
            tot_pe = sum(pe_oi_l)
            pcr = (tot_pe / tot_ce) if tot_ce > 0 else 0.0

            om1, om2, om3 = st.columns(3)
            om1.metric("Total Call OI (Lacs)", f"{tot_ce:.2f}")
            om2.metric("Total Put OI (Lacs)", f"{tot_pe:.2f}")
            om3.metric("PCR", f"{pcr:.2f}")

            fig_oi = go.Figure()
            fig_oi.add_trace(go.Bar(x=strikes, y=ce_oi_l, name="Call OI (Lacs)", marker_color="#059669"))
            fig_oi.add_trace(go.Bar(x=strikes, y=pe_oi_l, name="Put OI (Lacs)", marker_color="#dc2626"))
            fig_oi.update_layout(barmode="group", template="plotly_white", height=380, margin=dict(l=10, r=10, t=20, b=20))
            st.plotly_chart(fig_oi, width="stretch")

# =====================================================================
# VIEW 1: STOCK / FUTURES DETAIL
# =====================================================================
elif st.session_state.view_mode == "detail":
    sym = st.session_state.selected_sym
    ikey = st.session_state.selected_key
    is_fut = st.session_state.detail_is_future or ikey.startswith("NSE_FO|")
    is_idx = ikey.startswith("NSE_INDEX|")
    base_sym = get_base_symbol(sym)
    lot_sz = lot_map.get(base_sym, 1)
    fut_info = get_nearest_future(base_sym, fut_map)

    h1, h2 = st.columns([1.2, 4.8])
    with h1:
        if st.button("← Back", key="btn_back_home", width="stretch"):
            if is_fut:
                # Future chart-la irundhu Back -> Spot chart-ku pogum
                sp_name, sp_key = get_spot_info(base_sym, eq_map)
                open_stock_detail(sp_name, sp_key, is_future=False)
            else:
                go_home()
    with h2:
        live_detail_header(sym, ikey)

    dt_sum, dt_mkt, dt_cht = st.tabs(["Summary", "Market", "Charts"])
    today = datetime.now(IST).date()
    to_str = today.strftime("%Y-%m-%d")

    with dt_sum:
        df_m = fetch_candles_v3(ikey, "months", 1, (today - timedelta(days=180)).strftime("%Y-%m-%d"), to_str)
        df_w = fetch_candles_v3(ikey, "weeks", 1, (today - timedelta(days=90)).strftime("%Y-%m-%d"), to_str)
        df_d = fetch_candles_v3(ikey, "days", 1, (today - timedelta(days=20)).strftime("%Y-%m-%d"), to_str)
        df_h = fetch_candles_v3(ikey, "hours", 1, (today - timedelta(days=12)).strftime("%Y-%m-%d"), to_str)
        df_hi = fetch_intraday_v3(ikey, "hours", 1)
        if not df_hi.empty:
            df_h = pd.concat([df_h, df_hi]).drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)

        lm, lw, ld = last_completed_bar(df_m, "month"), last_completed_bar(df_w, "week"), last_completed_bar(df_d, "day")
        m_piv = calc_cpr_pivots(lm["high"], lm["low"], lm["close"]) if lm is not None else None
        w_piv = calc_cpr_pivots(lw["high"], lw["low"], lw["close"]) if lw is not None else None
        d_piv = calc_cpr_pivots(ld["high"], ld["low"], ld["close"]) if ld is not None else None

        if len(df_h) >= 22 and (m_piv or w_piv or d_piv):
            mps = find_meeting_points_3tf(m_piv, w_piv, d_piv, 90.0)
            df_h["rsi"] = calc_rsi(df_h["close"], 14)
            rsi_val = round(float(df_h["rsi"].iloc[-1]), 1) if not pd.isna(df_h["rsi"].iloc[-1]) else 0.0
            avg_v = float(df_h["volume"].iloc[-21:-1].mean())
            live_summary_buy_sell_panel(sym, ikey, is_idx, lot_sz, w_piv, mps, df_h.iloc[-1], avg_v, rsi_val)

            st.markdown("#### 🎯 Meeting Points (Monthly + Weekly + Daily)")
            if mps:
                render_html_table(pd.DataFrame(mps[:12]))
            else:
                st.info("Indha stock-la 90%+ match aagura Monthly/Weekly/Daily Meeting Point ipo illa.")

            if d_piv:
                st.markdown(f"""
                <div class="up-card">
                    <div style="font-size:16px;font-weight:800;margin-bottom:4px;">Day CPR & Pivots</div>
                    <div class="up-grid4">
                        <div><div class="up-lbl">TC</div><div class="up-val">{d_piv['TC']:,.2f}</div></div>
                        <div><div class="up-lbl">Pivot (P)</div><div class="up-val">{d_piv['P']:,.2f}</div></div>
                        <div><div class="up-lbl">BC</div><div class="up-val">{d_piv['BC']:,.2f}</div></div>
                        <div><div class="up-lbl">R1 / S1</div><div class="up-val">{d_piv['R1']:,.2f} / {d_piv['S1']:,.2f}</div></div>
                    </div>
                </div>
                """, unsafe_allow_html=True)

            if w_piv:
                st.markdown(f"""
                <div class="up-card">
                    <div style="font-size:16px;font-weight:800;margin-bottom:4px;">Week CPR & Pivots</div>
                    <div class="up-grid4">
                        <div><div class="up-lbl">TC</div><div class="up-val">{w_piv['TC']:,.2f}</div></div>
                        <div><div class="up-lbl">Pivot (P)</div><div class="up-val">{w_piv['P']:,.2f}</div></div>
                        <div><div class="up-lbl">BC</div><div class="up-val">{w_piv['BC']:,.2f}</div></div>
                        <div><div class="up-lbl">R1 / S1</div><div class="up-val">{w_piv['R1']:,.2f} / {w_piv['S1']:,.2f}</div></div>
                    </div>
                </div>
                """, unsafe_allow_html=True)
        else:
            st.info("Meeting Point calculate panna podhumaana data illa.")

    with dt_mkt:
        live_market_depth(ikey)

    with dt_cht:
        # Row 1: Timeframe | CPR | Piv | Y-Range
        ct1, ct2, ct3, ct4 = st.columns([1.2, 0.75, 0.75, 1.5])
        with ct1:
            st.markdown("<span class='one-row-bar'></span>", unsafe_allow_html=True)
            tf = st.selectbox("Timeframe", ["1 min", "5 min", "15 min", "30 min", "1 hour", "1 day", "1 week"], index=4, label_visibility="collapsed")
        with ct2:
            show_cpr = st.checkbox("CPR", value=True, key="chk_cpr")
        with ct3:
            show_std_piv = st.checkbox("Piv", value=True, key="chk_std_piv")
        with ct4:
            y_mode = st.selectbox("Y-Range", ["Spot + 2–3 Levels", "Full (S5–R5)", "Custom Adjust", "Auto"], index=0, label_visibility="collapsed", key="y_mode")

        # Row 2: FUTURES | OPTION buttons (right below Row 1)
        f1, f2 = st.columns(2)
        with f1:
            st.markdown("<span class='one-row-bar'></span>", unsafe_allow_html=True)
            fut_lbl = "SPOT" if is_fut else "FUTURES"
            if st.button(fut_lbl, key="btn_chart_fut_toggle", width="stretch"):
                if is_fut:
                    sp_name, sp_key = get_spot_info(base_sym, eq_map)
                    open_stock_detail(sp_name, sp_key, is_future=False)
                elif fut_info:
                    open_stock_detail(fut_info["trading_symbol"], fut_info["instrument_key"], is_future=True)
                else:
                    st.warning(f"{base_sym}-ku Futures contract kidaikkala.")
        with f2:
            if st.button("OPTION", key="btn_chart_open_oc", width="stretch"):
                st.session_state.oc_mode = "FUTURES" if is_fut else "SPOT"
                st.session_state.view_mode = "option_chain"
                st.rerun(scope="app")

        y_pad_pct = st.slider("Up / Down Zoom % (R5 ↔ S5)", -50, 500, 150, 10) if y_mode == "Custom Adjust" else 0.0
        live_chart_panel(sym, ikey, tf, show_cpr, show_std_piv, y_mode, y_pad_pct)

# =====================================================================
# VIEW 2: HOME
# =====================================================================
else:
    live_top_indices(lot_map, expiries_map)

    b1, b2, b3 = st.columns([1.3, 3.3, 1.4])
    with b1:
        st.markdown("<div class='up-brand'>Market.tech</div>", unsafe_allow_html=True)
    with b2:
        q_sym = st.text_input("Search", placeholder="Search stock (e.g. LT, LT FUT, EICHERMOT FUT, NIFTY FUT)", label_visibility="collapsed").strip().upper()
    with b3:
        run_scan = st.button("🔍 Scan Next Day", width="stretch")

    if q_sym:
        wants_fut = ("FUT" in q_sym) or ("FUTURE" in q_sym)
        base_q = get_base_symbol(q_sym)
        if wants_fut:
            fi = get_nearest_future(base_q, fut_map)
            if fi:
                open_stock_detail(fi["trading_symbol"], fi["instrument_key"], is_future=True)
            else:
                st.warning(f"{base_q}-ku Futures contract kidaikkala.")
        else:
            sp_name, sp_key = get_spot_info(base_q, eq_map)
            if sp_key:
                open_stock_detail(sp_name, sp_key, is_future=False)

    if run_scan:
        today = datetime.now(IST).date()
        to_str = today.strftime("%Y-%m-%d")
        d_from = (today - timedelta(days=20)).strftime("%Y-%m-%d")
        m_from = (today - timedelta(days=180)).strftime("%Y-%m-%d")
        w_from = (today - timedelta(days=90)).strftime("%Y-%m-%d")
        now_ist = datetime.now(IST)
        use_today = now_ist.hour >= 16
        candidates = [w for w in watchlist if not w["is_index"]]

        prog = st.progress(0, text="Scanning NIFTY 50 (5), Overall (5) & Near Meeting Point (5)...")
        nifty_hits, overall_hits, near_mp_hits = [], [], []

        for idx, item in enumerate(candidates):
            prog.progress((idx + 1) / len(candidates))
            ikey = item["instrument_key"]
            df_d = fetch_candles_v3(ikey, "days", 1, d_from, to_str)
            if len(df_d) < 2:
                continue
            pd_bar = df_d.iloc[-1] if use_today else last_completed_bar(df_d, "day")
            if pd_bar is None:
                continue
            pi = df_d.index[df_d["timestamp"] == pd_bar["timestamp"]][0]
            if pi == 0:
                continue
            pc = float(df_d.iloc[pi - 1]["close"])
            o, h, l, c = float(pd_bar["open"]), float(pd_bar["high"]), float(pd_bar["low"]), float(pd_bar["close"])
            if h - l <= 0 or pc <= 0:
                continue
            gain = ((c - pc) / pc) * 100.0
            body = ((c - o) / (h - l)) * 100.0 if c > o else 0.0

            if 3.0 <= gain <= 5.0 and c > o and body >= 70.0:
                rec = {**item, "gain_pct": round(gain, 2), "body_pct": round(body, 1)}
                if item["symbol"] in NIFTY_50_SET:
                    nifty_hits.append(rec)
                else:
                    overall_hits.append(rec)
            else:
                df_m = fetch_candles_v3(ikey, "months", 1, m_from, to_str)
                df_w = fetch_candles_v3(ikey, "weeks", 1, w_from, to_str)
                lm, lw, ld = last_completed_bar(df_m, "month"), last_completed_bar(df_w, "week"), last_completed_bar(df_d, "day")
                m_piv = calc_cpr_pivots(lm["high"], lm["low"], lm["close"]) if lm is not None else None
                w_piv = calc_cpr_pivots(lw["high"], lw["low"], lw["close"]) if lw is not None else None
                d_piv = calc_cpr_pivots(ld["high"], ld["low"], ld["close"]) if ld is not None else None
                mps = find_meeting_points_3tf(m_piv, w_piv, d_piv, 90.0)
                if mps:
                    closest = min(mps, key=lambda x: abs(c - x["level"]) / x["level"])
                    dist_pct = abs(c - closest["level"]) / closest["level"] * 100.0
                    if dist_pct <= 1.5:
                        near_mp_hits.append({
                            **item,
                            "gain_pct": round(gain, 2),
                            "body_pct": round(abs(c - o) / (h - l) * 100.0, 1),
                            "mp_label": closest["label"],
                            "mp_side": closest["side"],
                            "mp_level": closest["level"],
                            "dist_pct": round(dist_pct, 2),
                        })

        prog.empty()
        nifty_hits.sort(key=lambda x: x["gain_pct"], reverse=True)
        overall_hits.sort(key=lambda x: x["gain_pct"], reverse=True)
        near_mp_hits.sort(key=lambda x: x["dist_pct"])

        save_daily_scan({
            "scan_time": now_ist.strftime("%Y-%m-%d %H:%M IST"),
            "nifty50": nifty_hits[:5],
            "overall": overall_hits[:5],
            "near_mp": near_mp_hits[:5],
        })

        for rec in (nifty_hits[:5] + overall_hits[:5]):
            send_mobile_notification(
                title=f"SHORTLIST SPOT: {rec['name']}",
                message=f"+{rec['gain_pct']}% | Body {rec['body_pct']}% — Tap to open Summary",
                sym=rec["name"], ikey=rec["instrument_key"], dedup_key=f"SPOT_{rec['symbol']}",
            )
        for rec in near_mp_hits[:5]:
            send_mobile_notification(
                title=f"NEAR MP SPOT: {rec['name']}",
                message=f"{rec['mp_side']} {rec['mp_label']} (₹{rec['mp_level']:,.2f}) | Dist {rec['dist_pct']}%",
                sym=rec["name"], ikey=rec["instrument_key"], dedup_key=f"MP_{rec['symbol']}",
            )
        st.rerun()

    saved_scan = load_daily_scan()
    t_wl, t_sc, t_pj = st.tabs(["Watchlist", "Screeners (5 + 5 + 5)", "Auto Paper Trade & Archive"])

    with t_wl:
        display_list = saved_scan.get("overall", [])[:5] if saved_scan.get("overall") else watchlist[:10]
        live_watchlist_panel(display_list, "wl")

    with t_sc:
        if not saved_scan:
            st.info("Market close (4:00 PM) appuram **🔍 Scan Next Day** click pannunga — **NIFTY 50 (5)** + **Overall F&O (5)** + **Near Meeting Point (5)** stocks inga save aagum.")
        else:
            st.caption(f"Last Scan: {saved_scan.get('scan_time', '')}")
            st.markdown("#### 🏆 NIFTY 50 Shortlist (Top 5)")
            n50 = saved_scan.get("nifty50", [])
            if not n50:
                st.write("Indha formula-ku match aagura NIFTY 50 stocks illa.")
            else:
                for w in n50:
                    if st.button(f"📈 {w['name']}  |  +{w['gain_pct']}%  |  Body {w['body_pct']}%", key=f"sc_n_{w['symbol']}", width="stretch"):
                        open_stock_detail(w["name"], w["instrument_key"], is_future=False)

            st.markdown("#### 🔥 Overall F&O Shortlist (Top 5 — excl. NIFTY 50)")
            ovr = saved_scan.get("overall", [])
            if not ovr:
                st.write("Indha formula-ku match aagura stocks illa.")
            else:
                for w in ovr:
                    if st.button(f"📈 {w['name']}  |  +{w['gain_pct']}%  |  Body {w['body_pct']}%", key=f"sc_o_{w['symbol']}", width="stretch"):
                        open_stock_detail(w["name"], w["instrument_key"], is_future=False)

            st.markdown("#### 🎯 Near Meeting Point (Top 5 — Separate)")
            nmp = saved_scan.get("near_mp", [])
            if not nmp:
                st.write("Meeting point pakkathula (≤ 1.5%) ipo stocks illa.")
            else:
                for w in nmp:
                    if st.button(f"🎯 {w['name']}  |  {w['mp_side']} {w['mp_label']} (₹{w['mp_level']:,.2f})  |  Body {w.get('body_pct', 0)}%  |  Dist {w['dist_pct']}%", key=f"sc_mp_{w['symbol']}", width="stretch"):
                        open_stock_detail(w["name"], w["instrument_key"], is_future=False)

    with t_pj:
        st.markdown("### 🤖 Automatic Hedge Paper Trade Journal")
        st.caption("SL breach aanaa Futures close pannaadhu — automatic-ah opposite ATM Option (PE/CE) Buy panni hedge pannum. Combined Net P&L > ₹0 vandhadhum auto-exit aagum.")
        all_trades = load_paper_trades()
        curr_month = datetime.now(IST).strftime("%Y-%m")
        curr_trades = [t for t in all_trades if t["month"] == curr_month]
        past_months = sorted({t["month"] for t in all_trades if t["month"] != curr_month}, reverse=True)

        pt_curr, pt_past = st.tabs([f"Current Month ({curr_month})", "Past Months Archive"])

        with pt_curr:
            open_c = [t for t in curr_trades if t["status"] in ("OPEN", "HEDGED")]
            closed_c = [t for t in curr_trades if t["status"] == "CLOSED"]
            total_pnl = sum(t["pnl"] for t in closed_c)
            wins = sum(1 for t in closed_c if t["pnl"] > 0)
            wr = (wins / len(closed_c) * 100.0) if closed_c else 0.0

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Active / Hedged", len(open_c))
            m2.metric("Closed Trades", len(closed_c))
            m3.metric("Win Rate", f"{wr:.1f}%")
            m4.metric("Net P&L", f"₹{total_pnl:,.2f}")

            if open_c:
                st.markdown("#### 🟢 Active Positional Trades (Auto Hedge Enabled)")
                for t in open_c:
                    q = fetch_live_quotes([t["instrument_key"]]).get(t["instrument_key"], {})
                    cmp = float(q.get("ltp") or t["entry"])
                    fut_pnl = ((cmp - t["entry"]) if t["side"] == "BUY" else (t["entry"] - cmp)) * t["qty"]
                    if t.get("hedge_active"):
                        hq = fetch_live_quotes([t["hedge_key"]]).get(t["hedge_key"], {}) if t.get("hedge_key") else {}
                        h_cmp = float(hq.get("ltp") or t.get("hedge_entry", 0.0))
                        h_pnl = (h_cmp - float(t.get("hedge_entry", 0.0))) * t["qty"]
                        st.markdown(f"""
                        <div class="up-card up-hedge-card" style="padding:12px 16px;margin-bottom:10px;">
                            <span class="up-badge bg-blue">HEDGED ({t['hedge_type']} {t['hedge_strike']})</span>
                            &nbsp;<b style="font-size:16px;">{t['symbol']}</b> ({t['side']} {t['qty']} qty) | Open: <code>{t['open_date']}</code> | Fut Entry: ₹{t['entry']:,.2f} | Opt Entry: ₹{t['hedge_entry']:,.2f}<br>
                            <span style="font-size:14px;">Futures P&L: <b>₹{fut_pnl:,.2f}</b> &nbsp;|&nbsp; Option Hedge P&L: <b>₹{h_pnl:,.2f}</b> &nbsp;|&nbsp; <b>Combined Net P&L: ₹{fut_pnl + h_pnl:,.2f}</b></span>
                        </div>
                        """, unsafe_allow_html=True)
                    else:
                        st.markdown(f"""
                        <div class="up-card" style="padding:12px 16px;margin-bottom:10px;font-size:14px;">
                            <b style="font-size:16px;">{t['symbol']}</b> ({t['side']} {t['qty']} qty) &nbsp;|&nbsp; Open: <code>{t['open_date']}</code> &nbsp;|&nbsp; Entry: <b>₹{t['entry']:,.2f}</b> &nbsp;|&nbsp; Hedge Trigger (SL): <b style="color:#2563eb;">₹{t['sl']:,.2f}</b> &nbsp;|&nbsp; Target: <b style="color:#059669;">₹{t['target']:,.2f}</b> &nbsp;|&nbsp; Live P&L: <b>₹{fut_pnl:,.2f}</b>
                        </div>
                        """, unsafe_allow_html=True)

            if closed_c:
                st.markdown("#### ✅ Closed Trades (This Month)")
                cols = ["open_date", "close_date", "symbol", "side", "qty", "entry", "exit_price", "hedge_type", "hedge_strike", "hedge_pnl", "exit_reason", "pnl"]
                df_curr = pd.DataFrame(closed_c)
                for c in cols:
                    if c not in df_curr.columns:
                        df_curr[c] = ""
                render_html_table(df_curr[cols])
            elif not open_c:
                st.info("Live market hours (9 AM–4 PM) appo Daily Scan shortlist-la M/W/D Meeting Point trigger vandhaa automatic-ah 1 lot Futures position open aagum.")

        with pt_past:
            if not past_months:
                st.info("Past month backup data innum illa (next month-la automatic-ah inga archive aagum).")
            else:
                sel_m = st.selectbox("Select Month", past_months)
                m_trades = [t for t in all_trades if t["month"] == sel_m]
                m_pnl = sum(t["pnl"] for t in m_trades if t["status"] == "CLOSED")
                st.markdown(f"**Month:** `{sel_m}` &nbsp;|&nbsp; **Trades:** {len(m_trades)} &nbsp;|&nbsp; **Net P&L:** `₹{m_pnl:,.2f}`")

                df_past = pd.DataFrame(m_trades)
                cols_show = ["id", "open_date", "close_date", "symbol", "side", "qty", "entry", "exit_price", "hedge_type", "hedge_pnl", "exit_reason", "pnl", "status"]
                for c in cols_show:
                    if c not in df_past.columns:
                        df_past[c] = ""
                render_html_table(df_past[cols_show])

                csv_text = df_past[cols_show].to_csv(index=False)
                st.download_button(f"⬇️ Download {sel_m} CSV", csv_text, file_name=f"paper_trades_{sel_m}.csv", mime="text/csv")
                with st.expander(f"📋 Copy {sel_m} Data"):
                    st.code(csv_text, language="csv")

                st.markdown("#### 🗑️ Selective Delete")
                del_ids = st.multiselect(
                    "Delete panna vendiya trade IDs select pannunga:",
                    options=[t["id"] for t in m_trades],
                    format_func=lambda tid: next((f"{x['id']} | {x['symbol']} {x['side']} | {x['open_date']} | ₹{x['pnl']}" for x in m_trades if x["id"] == tid), tid),
                )
                if del_ids and st.button("Delete Selected Trades", type="primary"):
                    remaining = [t for t in all_trades if t["id"] not in set(del_ids)]
                    save_paper_trades(remaining)
                    st.success(f"{len(del_ids)} trade(s) delete aagiduchu.")
                    st.rerun()
