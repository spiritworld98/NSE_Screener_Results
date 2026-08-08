"""
scripts/scan.py
----------------
Runs inside GitHub Actions (server-side, so no CORS issue).
Fetches NSE result announcements, extracts financials, scores them,
and writes results to data/candidates.json + data/history.json
for the static dashboard (index.html) to read.
"""

import os
import re
import json
import time
from datetime import datetime

import requests

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

try:
    import yfinance as yf
    import pandas as pd
except ImportError:
    yf = None
    pd = None


# ---- Config ----
MIN_MARGIN_GROWTH = 20.0
MIN_PAT_GROWTH = 20.0
UNDERVALUED_FACTOR = 0.9
DMA_SHORT, DMA_LONG = 50, 200
WEIGHTS = {"pat": 0.35, "margin": 0.25, "undervalued": 0.20, "trend": 0.20}
MIN_SCORE = 60.0

NSE_BASE = "https://www.nseindia.com"
NSE_ANNOUNCEMENTS = "/api/corporate-announcements?index=equities"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
}

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
CANDIDATES_PATH = os.path.join(DATA_DIR, "candidates.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
DOWNLOAD_DIR = "/tmp/pdfs"


def log(msg):
    print(f"[scan] {msg}")


def load_json(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def get_session():
    s = requests.Session()
    s.headers.update(HEADERS)
    s.get(NSE_BASE, timeout=10)
    time.sleep(1)
    return s


def fetch_announcements(session):
    try:
        resp = session.get(NSE_BASE + NSE_ANNOUNCEMENTS, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        log(f"fetch failed: {e}")
        return []
    return [a for a in data if "result" in a.get("subject", "").lower()]


def download_pdf(url, dest, session):
    try:
        resp = session.get(url, timeout=20)
        resp.raise_for_status()
        with open(dest, "wb") as f:
            f.write(resp.content)
        return True
    except Exception as e:
        log(f"pdf download failed ({url}): {e}")
        return False


ROW_KEYWORDS = {
    "revenue": ["total income from operations", "revenue from operations", "total revenue"],
    "operating_profit": ["profit from operations before other income", "operating profit", "ebitda"],
    "net_profit": ["net profit for the period", "profit for the period", "net profit after tax"],
    "eps": ["earnings per share", "basic eps"],
}


def extract_number(line):
    m = re.findall(r"\(?-?[\d,]+\.\d+\)?|\(?-?[\d,]+\)?", line)
    if not m:
        return None
    raw = m[0].replace(",", "")
    neg = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()")
    try:
        v = float(raw)
        return -v if neg else v
    except ValueError:
        return None


def extract_financials(pdf_path):
    found = {"revenue": None, "operating_profit": None, "net_profit": None, "eps": None}
    if pdfplumber is None:
        return {**found, "operating_margin": None}
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ""
                for line in text.split("\n"):
                    lower = line.lower()
                    for field, kws in ROW_KEYWORDS.items():
                        if found[field] is not None:
                            continue
                        if any(k in lower for k in kws):
                            v = extract_number(line)
                            if v is not None:
                                found[field] = v
    except Exception as e:
        log(f"pdf parse failed: {e}")
    margin = None
    if found["revenue"] and found["operating_profit"] and found["revenue"] != 0:
        margin = round((found["operating_profit"] / found["revenue"]) * 100, 2)
    found["operating_margin"] = margin
    return found


def get_trend_and_valuation(symbol, eps):
    result = {"stock_pe": None, "sector_pe": None, "is_undervalued": False,
              "is_trending": False, "price": None}
    if yf is None:
        return result
    try:
        ticker = yf.Ticker(f"{symbol}.NS")
        df = ticker.history(period="1y")
        if df.empty:
            df = yf.Ticker(f"{symbol}.BO").history(period="1y")
        if not df.empty and len(df) >= DMA_LONG:
            df["dma_s"] = df["Close"].rolling(DMA_SHORT).mean()
            df["dma_l"] = df["Close"].rolling(DMA_LONG).mean()
            last = df.iloc[-1]
            price, s, l = last["Close"], last["dma_s"], last["dma_l"]
            result["price"] = round(price, 2)
            if pd.notna(s) and pd.notna(l):
                result["is_trending"] = bool(price > s > l)
            if eps and price:
                result["stock_pe"] = round(price / eps, 2)
        info = ticker.info
        result["sector_pe"] = info.get("trailingPE")
        if result["stock_pe"] and result["sector_pe"]:
            result["is_undervalued"] = result["stock_pe"] <= result["sector_pe"] * UNDERVALUED_FACTOR
    except Exception as e:
        log(f"valuation/trend failed for {symbol}: {e}")
    return result


def score(margin_growth, pat_growth, undervalued, trending):
    cap = lambda v: max(0, min(v, 100))
    s = (cap(pat_growth) * WEIGHTS["pat"] + cap(margin_growth) * WEIGHTS["margin"]
         + (100 if undervalued else 0) * WEIGHTS["undervalued"]
         + (100 if trending else 0) * WEIGHTS["trend"])
    return round(s, 1)


def pct_change(curr, prev):
    if not prev:
        return None
    return round(((curr - prev) / abs(prev)) * 100, 2)


def main():
    history = load_json(HISTORY_PATH, {})   # symbol -> {quarter_label: {...financials}}
    candidates = load_json(CANDIDATES_PATH, {"generated_at": None, "results": []})

    session = get_session()
    announcements = fetch_announcements(session)
    log(f"found {len(announcements)} result announcements")

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    new_results = []

    for item in announcements:
        symbol = item.get("symbol", "UNKNOWN")
        pdf_url = item.get("attachmentFile")
        quarter_label = item.get("an_dt", datetime.now().isoformat())[:11]
        if not pdf_url:
            continue

        symbol_history = history.setdefault(symbol, {})
        if quarter_label in symbol_history:
            continue   # already processed this filing

        pdf_path = os.path.join(DOWNLOAD_DIR, f"{symbol}_{int(time.time())}.pdf")
        if not download_pdf(pdf_url, pdf_path, session):
            continue

        fin = extract_financials(pdf_path)
        if fin["revenue"] is None or fin["net_profit"] is None:
            log(f"{symbol}: missing core financials, skipped")
            continue

        symbol_history[quarter_label] = fin

        prev_labels = [l for l in symbol_history if l != quarter_label]
        if not prev_labels:
            log(f"{symbol}: baseline saved, no prior quarter to compare")
            continue

        prev = symbol_history[prev_labels[-1]]
        margin_growth = pct_change(fin["operating_margin"], prev["operating_margin"]) if fin["operating_margin"] and prev["operating_margin"] else None
        pat_growth = pct_change(fin["net_profit"], prev["net_profit"])

        if margin_growth is None or pat_growth is None:
            continue
        if margin_growth < MIN_MARGIN_GROWTH or pat_growth < MIN_PAT_GROWTH:
            log(f"{symbol}: below growth threshold ({margin_growth}%, {pat_growth}%)")
            continue

        val_trend = get_trend_and_valuation(symbol, fin["eps"])
        s = score(margin_growth, pat_growth, val_trend["is_undervalued"], val_trend["is_trending"])

        entry = {
            "symbol": symbol,
            "quarter": quarter_label,
            "margin_growth": margin_growth,
            "pat_growth": pat_growth,
            "is_undervalued": val_trend["is_undervalued"],
            "is_trending": val_trend["is_trending"],
            "stock_pe": val_trend["stock_pe"],
            "sector_pe": val_trend["sector_pe"],
            "price": val_trend["price"],
            "score": s,
            "qualifies": (margin_growth >= MIN_MARGIN_GROWTH and pat_growth >= MIN_PAT_GROWTH
                          and val_trend["is_undervalued"] and val_trend["is_trending"]
                          and s >= MIN_SCORE),
            "detected_at": datetime.utcnow().isoformat() + "Z",
        }
        new_results.append(entry)
        log(f"{symbol}: score {s}, qualifies={entry['qualifies']}")

    candidates["results"] = new_results + candidates.get("results", [])
    candidates["results"] = candidates["results"][:200]   # keep last 200
    candidates["generated_at"] = datetime.utcnow().isoformat() + "Z"

    save_json(CANDIDATES_PATH, candidates)
    save_json(HISTORY_PATH, history)
    log(f"wrote {len(new_results)} new results, {len(candidates['results'])} total on file")


if __name__ == "__main__":
    main()
