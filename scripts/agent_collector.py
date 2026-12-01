#!/usr/bin/env python3
"""
Sarraf Pulse (نبض الصرف) — 24/7 Autonomous Exchange Rate Collector Agent
Collects live Iranian Toman (Street & Bourse/ICE) and Iraqi Dinar (Street & Official CBI)
rates with multi-source fallbacks, validation, cross-rate arbitrage math, and history tracking.
"""

from __future__ import annotations

import html
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
LATEST_FILE = DATA_DIR / "latest.json"
HISTORY_FILE = DATA_DIR / "history.json"
MAX_HISTORY_POINTS = 672  # 7 days at 15-minute intervals

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, application/xhtml+xml, */*",
    "Accept-Language": "ar,en-US;q=0.9,fa;q=0.8",
    "Cache-Control": "no-cache",
}


def make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


SSL_CTX = make_ssl_context()


def http_get(url: str, timeout: int = 12) -> tuple[str | None, int, str | None]:
    """Fetch URL and return (text, latency_ms, error)."""
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            ms = int((time.monotonic() - t0) * 1000)
            return raw, ms, None
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        return None, ms, f"{type(exc).__name__}: {exc}"


def parse_num(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    # Convert Persian/Arabic-Indic digits to ASCII
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬،", "01234567890123456789,,")
    s = s.translate(trans).replace(",", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def load_previous() -> dict[str, Any]:
    if LATEST_FILE.exists():
        try:
            return json.loads(LATEST_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def load_history() -> list[dict[str, Any]]:
    if HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def collect_tgju() -> tuple[dict[str, Any], dict[str, Any]]:
    url = "https://call1.tgju.org/ajax.json"
    body, ms, err = http_get(url, timeout=14)
    status = {"id": "tgju", "name": "TGJU (شبكة طلا وأرز)", "url": "https://www.tgju.org", "ok": False, "latency_ms": ms, "error": err}
    if not body:
        return {}, status
    try:
        data = json.loads(body)
        curr = data.get("current", {})

        def get_item(key: str) -> dict[str, Any] | None:
            v = curr.get(key)
            if not isinstance(v, dict):
                return None
            p = parse_num(v.get("p"))
            if not p or p <= 0:
                return None
            return {
                "rial": p,
                "toman": round(p / 10, 2),
                "high_toman": round((parse_num(v.get("h")) or p) / 10, 2),
                "low_toman": round((parse_num(v.get("l")) or p) / 10, 2),
                "change_pct": parse_num(v.get("dp")) or 0.0,
                "direction": "up" if v.get("dt") == "high" else ("down" if v.get("dt") == "low" else "flat"),
                "source_time": v.get("t", ""),
            }

        out: dict[str, Any] = {}
        # Free market street dollar
        street = get_item("price_dollar_rl") or get_item("price_dollar_dt")
        if street:
            out["street"] = street

        # Official Exchange Center / Bourse (ICE - مرکز مبادله ارز و طلا)
        bourse_cash = get_item("ice_exchange_exusd_sell")
        bourse_transfer_sell = get_item("ice_transfer_usd_sell")
        bourse_transfer_buy = get_item("ice_transfer_usd_buy")
        bourse = bourse_cash or bourse_transfer_sell
        if bourse:
            out["bourse"] = bourse
        if bourse_transfer_sell:
            out["bourse_transfer_sell"] = bourse_transfer_sell
        if bourse_transfer_buy:
            out["bourse_transfer_buy"] = bourse_transfer_buy

        # Tether (USDT/IRT)
        tether = get_item("crypto-tether-irr")
        if tether:
            out["tether"] = tether

        # Direct IQD -> Toman rate in Tehran market
        iqd = get_item("price_iqd")
        if iqd:
            out["iqd_to_toman"] = iqd

        # Tehran local exchanges average (for transparency)
        exchanges = []
        for ex_key, ex_label in [
            ("sabaexchange_usd_sell", "صرافی صبا"),
            ("altinexchange_usd_sell", "صرافی آلتین"),
            ("mojtahedi_usd_sell", "صرافی مجتهدی"),
            ("melalexchangeco_usd_sell", "صرافی ملل"),
        ]:
            item = get_item(ex_key)
            if item and item["toman"] > 50000:
                exchanges.append({"name": ex_label, "toman": item["toman"], "source_time": item["source_time"]})
        if exchanges:
            out["tehran_exchanges"] = exchanges

        if out:
            status["ok"] = True
            status["error"] = None
        return out, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_nobitex() -> tuple[dict[str, Any], dict[str, Any]]:
    url = "https://apiv2.nobitex.ir/market/stats?srcCurrency=usdt&dstCurrency=rls"
    body, ms, err = http_get(url, timeout=12)
    status = {"id": "nobitex", "name": "Nobitex (USDT/IRT 24/7)", "url": "https://nobitex.ir", "ok": False, "latency_ms": ms, "error": err}
    if not body:
        return {}, status
    try:
        data = json.loads(body)
        stats = data.get("stats", {}).get("usdt-rls", {})
        latest = parse_num(stats.get("latest"))
        if not latest or latest <= 0:
            status["error"] = "Empty stats"
            return {}, status
        best_sell = parse_num(stats.get("bestSell")) or latest
        best_buy = parse_num(stats.get("bestBuy")) or latest
        day_high = parse_num(stats.get("dayHigh")) or latest
        day_low = parse_num(stats.get("dayLow")) or latest
        day_change = parse_num(stats.get("dayChange")) or 0.0
        status["ok"] = True
        status["error"] = None
        return {
            "toman": round(latest / 10, 2),
            "sell_toman": round(best_sell / 10, 2),
            "buy_toman": round(best_buy / 10, 2),
            "high_toman": round(day_high / 10, 2),
            "low_toman": round(day_low / 10, 2),
            "change_pct": abs(day_change),
            "signed_change_pct": day_change,
            "direction": "up" if day_change > 0 else ("down" if day_change < 0 else "flat"),
        }, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_wallex() -> tuple[dict[str, Any], dict[str, Any]]:
    url = "https://api.wallex.ir/v1/markets"
    body, ms, err = http_get(url, timeout=12)
    status = {"id": "wallex", "name": "Wallex (USDT/TMN)", "url": "https://wallex.ir", "ok": False, "latency_ms": ms, "error": err}
    if not body:
        return {}, status
    try:
        data = json.loads(body)
        sym = data.get("result", {}).get("symbols", {}).get("USDTTMN", {})
        st = sym.get("stats", {})
        last_price = parse_num(st.get("lastPrice"))
        if not last_price or last_price <= 0:
            status["error"] = "Missing USDTTMN"
            return {}, status
        ch = parse_num(st.get("24h_ch")) or 0.0
        status["ok"] = True
        status["error"] = None
        return {
            "toman": round(last_price, 2),
            "high_toman": round(parse_num(st.get("24h_highPrice")) or last_price, 2),
            "low_toman": round(parse_num(st.get("24h_lowPrice")) or last_price, 2),
            "change_pct": abs(ch),
            "signed_change_pct": ch,
            "direction": "up" if ch > 0 else ("down" if ch < 0 else "flat"),
        }, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_shafaq() -> tuple[dict[str, Any], dict[str, Any]]:
    """Collect live Baghdad (Al-Kifah & Al-Harithiya), local shops, and Erbil USD/IQD rates from Shafaq News."""
    home_url = "https://shafaq.com/ar"
    body, ms1, err = http_get(home_url, timeout=12)
    status = {"id": "shafaq", "name": "شفق نيوز (الكفاح وأربيل)", "url": "https://shafaq.com/ar", "ok": False, "latency_ms": ms1, "error": err}
    if not body:
        return {}, status
    try:
        links = re.findall(r'href="([^"]*(?:دولار|الدولار|%D8%AF%D9%88%D9%84%D8%A7%D8%B1)[^"]*)"', body)
        # Prefer economy / Baghdad-Erbil exchange rate articles
        econ_links = []
        for l in dict.fromkeys(links):
            u = l if l.startswith("http") else "https://shafaq.com" + l
            dec = urllib.parse.unquote(u)
            if any(k in dec for k in ["بغداد", "اربيل", "أربيل", "الكفاح", "الصرف", "اقتص"]):
                econ_links.append(u)
        if not econ_links:
            status["error"] = "No recent Baghdad/Erbil dollar article found"
            return {}, status

        for candidate in econ_links[:3]:
            parts = urllib.parse.urlsplit(candidate)
            safe_u = urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, urllib.parse.quote(urllib.parse.unquote(parts.path)), parts.query, "")
            )
            art, ms2, err2 = http_get(safe_u, timeout=12)
            status["latency_ms"] = ms1 + ms2
            if not art:
                continue
            text = html.unescape(art)
            clean = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", text, flags=re.S)
            clean = re.sub(r"\s+", " ", clean)
            trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
            clean = clean.translate(trans)

            # Parse Baghdad Al-Kifah & Al-Harithiya rate
            m_kifah = re.search(
                r"(?:الكفاح|الحارثية).{0,140}?(1[345678][0-9][,\.]?[0-9]{3})",
                clean,
            )
            if not m_kifah:
                continue
            kifah_100 = int(m_kifah.group(1).replace(",", "").replace(".", ""))
            if not (120000 <= kifah_100 <= 350000):
                continue

            # Optional previous reference rate
            m_ref = re.search(
                r"(?:بعد أن سجلت|صباح اليوم|أمس|امس).{0,45}?(1[345678][0-9][,\.]?[0-9]{3})",
                clean[m_kifah.start() : m_kifah.start() + 300],
            )
            ref_100 = int(m_ref.group(1).replace(",", "").replace(".", "")) if m_ref else kifah_100

            # Optional Baghdad local shops sell & buy
            m_sell = re.search(r"سعر البيع\s*(1[345678][0-9][,\.]?[0-9]{3})", clean[m_kifah.start() : m_kifah.start() + 500])
            m_buy = re.search(r"سعر الشراء\s*(1[345678][0-9][,\.]?[0-9]{3})", clean[m_kifah.start() : m_kifah.start() + 550])
            shop_sell = int(m_sell.group(1).replace(",", "").replace(".", "")) if m_sell else round((kifah_100 + 500) / 250) * 250
            shop_buy = int(m_buy.group(1).replace(",", "").replace(".", "")) if m_buy else round((kifah_100 - 500) / 250) * 250

            # Optional Erbil rate
            erbil_sell = None
            m_erbil = re.search(r"(?:أربيل|اربيل).{0,120}?(1[345678][0-9][,\.]?[0-9]{3})", clean[m_kifah.start() : m_kifah.start() + 800])
            if m_erbil:
                erbil_sell = int(m_erbil.group(1).replace(",", "").replace(".", ""))

            pct = round(((kifah_100 - ref_100) / ref_100) * 100, 2) if ref_100 else 0.0
            direction = "up" if pct > 0 else ("down" if pct < 0 else "flat")

            status["ok"] = True
            status["error"] = None
            return {
                "per_100_usd": kifah_100,
                "per_1_usd": round(kifah_100 / 100, 2),
                "shop_sell_per_100": shop_sell,
                "shop_buy_per_100": shop_buy,
                "erbil_per_100": erbil_sell,
                "ref_per_100": ref_100,
                "change_pct": abs(pct),
                "signed_change_pct": pct,
                "direction": direction,
                "article_url": urllib.parse.unquote(candidate),
            }, status

        status["error"] = "Could not extract Al-Kifah rate from latest articles"
        return {}, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_binance_p2p_iqd() -> tuple[dict[str, Any], dict[str, Any]]:
    """Collect 24/7 live USDT/IQD P2P market median from Binance (continuous Iraqi market proxy)."""
    url = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"
    status = {"id": "binance_p2p_iqd", "name": "Binance P2P (USDT/IQD 24/7)", "url": "https://p2p.binance.com", "ok": False, "latency_ms": 0, "error": None}
    t0 = time.monotonic()
    try:
        out: dict[str, float] = {}
        for side, key in (("BUY", "buy_per_1"), ("SELL", "sell_per_1")):
            payload = json.dumps({"fiat": "IQD", "page": 1, "rows": 8, "tradeType": side, "asset": "USDT"}).encode()
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": HEADERS["User-Agent"]},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10, context=SSL_CTX) as r:
                data = json.loads(r.read().decode("utf-8", errors="ignore"))
                prices = sorted(float(x["adv"]["price"]) for x in data.get("data", []) if x.get("adv", {}).get("price"))
                if prices:
                    out[key] = round(prices[len(prices) // 2], 2)
        status["latency_ms"] = int((time.monotonic() - t0) * 1000)
        if out:
            mid = round(sum(out.values()) / len(out), 2)
            status["ok"] = True
            return {
                "per_1_usd": mid,
                "per_100_usd": round(mid * 100),
                "buy_per_100": round(out.get("buy_per_1", mid) * 100),
                "sell_per_100": round(out.get("sell_per_1", mid) * 100),
            }, status
        status["error"] = "Empty P2P book"
        return {}, status
    except Exception as exc:
        status["latency_ms"] = int((time.monotonic() - t0) * 1000)
        status["error"] = f"{type(exc).__name__}: {exc}"
        return {}, status


def collect_alssaa() -> tuple[dict[str, Any], dict[str, Any]]:
    url = "https://alssaa.com/"
    body, ms, err = http_get(url, timeout=14)
    status = {"id": "alssaa", "name": "شبكة الساعة (بغداد)", "url": "https://alssaa.com", "ok": False, "latency_ms": ms, "error": err}
    if not body:
        return {}, status
    try:
        out: dict[str, Any] = {}
        m_iqd = re.search(r"window\.ALSSAA_IQD_RATE\s*=\s*(\{[^;]+\});", body)
        if m_iqd:
            iqd = json.loads(m_iqd.group(1))
            val = parse_num(iqd.get("value"))
            if val and 100000 <= val <= 400000:
                ref = parse_num(iqd.get("ref")) or val
                pct = parse_num(iqd.get("pct")) or 0.0
                direction = iqd.get("dir", "flat")
                out["iqd_street"] = {
                    "per_100_usd": round(val),
                    "per_1_usd": round(val / 100, 2),
                    "ref_per_100": round(ref),
                    "change_pct": abs(pct),
                    "signed_change_pct": -abs(pct) if direction == "down" else abs(pct),
                    "direction": direction,
                    "fetched_at": iqd.get("fetched_at", ""),
                }

        m_gold = re.search(r"window\.ALSSAA_GOLD\s*=\s*(\{[^;]+\});", body)
        if m_gold:
            g = json.loads(m_gold.group(1))
            gv = parse_num(g.get("formatted"))
            if gv:
                out["gold_oz_usd"] = {
                    "price": gv,
                    "direction": g.get("dir", "flat"),
                    "change_pct": parse_num(g.get("pct")) or 0.0,
                }

        m_brent = re.search(r"window\.ALSSAA_BRENT\s*=\s*(\{[^;]+\});", body)
        if m_brent:
            b = json.loads(m_brent.group(1))
            bv = parse_num(b.get("formatted"))
            if bv:
                out["brent_usd"] = {
                    "price": bv,
                    "direction": b.get("dir", "flat"),
                    "change_pct": parse_num(b.get("pct")) or 0.0,
                }

        if "iqd_street" in out:
            status["ok"] = True
            status["error"] = None
        else:
            status["error"] = "ALSSAA_IQD_RATE not found"
        return out, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_cbi() -> tuple[dict[str, Any], dict[str, Any]]:
    url = "https://cbi.iq/"
    body, ms, err = http_get(url, timeout=14)
    status = {"id": "cbi", "name": "البنك المركزي العراقي (CBI)", "url": "https://cbi.iq", "ok": False, "latency_ms": ms, "error": err}
    if not body:
        return {}, status
    try:
        # Look for USD official rate in CBI page (typically 1310.000 or 1510.000 etc.)
        matches = re.findall(r"(?:USD|الدولار|US Dollar).{0,250}?(1[234567][0-9]{2}(?:\.[0-9]+)?)", body, re.S | re.I)
        val = None
        for m in matches:
            n = parse_num(m)
            if n and 1200 <= n <= 2200:
                val = n
                break
        if val:
            status["ok"] = True
            status["error"] = None
            return {
                "per_1_usd": round(val, 2),
                "per_100_usd": round(val * 100),
            }, status
        status["error"] = "Official USD rate pattern not matched"
        return {}, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_open_er_api() -> tuple[dict[str, Any], dict[str, Any]]:
    url = "https://open.er-api.com/v6/latest/USD"
    body, ms, err = http_get(url, timeout=12)
    status = {"id": "open_er_api", "name": "Open Exchange Rates (مرجعي)", "url": "https://open.er-api.com", "ok": False, "latency_ms": ms, "error": err}
    if not body:
        return {}, status
    try:
        data = json.loads(body)
        rates = data.get("rates", {})
        iqd = parse_num(rates.get("IQD"))
        irr = parse_num(rates.get("IRR"))
        if iqd and irr:
            status["ok"] = True
            status["error"] = None
            return {
                "iqd_per_1_usd": round(iqd, 2),
                "iqd_per_100_usd": round(iqd * 100),
                "irr_toman_per_1_usd": round(irr / 10, 2),
                "updated_utc": data.get("time_last_update_utc", ""),
            }, status
        status["error"] = "Missing IQD/IRR"
        return {}, status
    except Exception as exc:
        status["error"] = f"ParseError: {exc}"
        return {}, status


def collect_all() -> dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = load_previous()

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_tgju = pool.submit(collect_tgju)
        f_nobitex = pool.submit(collect_nobitex)
        f_wallex = pool.submit(collect_wallex)
        f_shafaq = pool.submit(collect_shafaq)
        f_binance_iqd = pool.submit(collect_binance_p2p_iqd)
        f_alssaa = pool.submit(collect_alssaa)
        f_cbi = pool.submit(collect_cbi)
        f_er = pool.submit(collect_open_er_api)

        tgju_data, tgju_st = f_tgju.result()
        nobitex_data, nobitex_st = f_nobitex.result()
        wallex_data, wallex_st = f_wallex.result()
        shafaq_data, shafaq_st = f_shafaq.result()
        binance_iqd_data, binance_iqd_st = f_binance_iqd.result()
        alssaa_data, alssaa_st = f_alssaa.result()
        cbi_data, cbi_st = f_cbi.result()
        er_data, er_st = f_er.result()

    sources = [tgju_st, nobitex_st, wallex_st, shafaq_st, binance_iqd_st, cbi_st, er_st]
    if alssaa_st["ok"]:
        sources.insert(4, alssaa_st)

    # --- 1. IRANIAN TOMAN (Street / Free Market) ---
    prev_iran = prev.get("iran", {})
    prev_iran_street = prev_iran.get("street", {})
    prev_iran_bourse = prev_iran.get("bourse", {})

    if "street" in tgju_data:
        iran_street = {
            "toman": tgju_data["street"]["toman"],
            "rial": tgju_data["street"]["rial"],
            "high_toman": tgju_data["street"]["high_toman"],
            "low_toman": tgju_data["street"]["low_toman"],
            "change_pct": tgju_data["street"]["change_pct"],
            "direction": tgju_data["street"]["direction"],
            "source": "TGJU (السوق الحر — طهران)",
            "source_time": tgju_data["street"]["source_time"],
            "live": True,
        }
    elif nobitex_data:
        iran_street = {
            "toman": nobitex_data["toman"],
            "rial": round(nobitex_data["toman"] * 10),
            "high_toman": nobitex_data["high_toman"],
            "low_toman": nobitex_data["low_toman"],
            "change_pct": nobitex_data["change_pct"],
            "direction": nobitex_data["direction"],
            "source": "Nobitex USDT/IRT (بديل مباشر 24/7)",
            "source_time": now_iso,
            "live": True,
        }
    elif wallex_data:
        iran_street = {
            "toman": wallex_data["toman"],
            "rial": round(wallex_data["toman"] * 10),
            "high_toman": wallex_data["high_toman"],
            "low_toman": wallex_data["low_toman"],
            "change_pct": wallex_data["change_pct"],
            "direction": wallex_data["direction"],
            "source": "Wallex USDT/TMN (بديل مباشر 24/7)",
            "source_time": now_iso,
            "live": True,
        }
    else:
        iran_street = {**prev_iran_street, "live": False}

    # --- 2. IRANIAN TOMAN (Bourse / ICE Official Exchange Center) ---
    if "bourse" in tgju_data:
        iran_bourse = {
            "toman": tgju_data["bourse"]["toman"],
            "rial": tgju_data["bourse"]["rial"],
            "transfer_sell_toman": tgju_data.get("bourse_transfer_sell", {}).get("toman", tgju_data["bourse"]["toman"]),
            "transfer_buy_toman": tgju_data.get("bourse_transfer_buy", {}).get("toman", round(tgju_data["bourse"]["toman"] * 0.99, 2)),
            "change_pct": tgju_data["bourse"]["change_pct"],
            "direction": tgju_data["bourse"]["direction"],
            "source": "مركز مبادلة العملات الإيراني (ICE / البورصة)",
            "source_time": tgju_data["bourse"]["source_time"],
            "live": True,
        }
    elif er_data:
        iran_bourse = {
            "toman": er_data["irr_toman_per_1_usd"],
            "rial": round(er_data["irr_toman_per_1_usd"] * 10),
            "transfer_sell_toman": er_data["irr_toman_per_1_usd"],
            "transfer_buy_toman": round(er_data["irr_toman_per_1_usd"] * 0.99, 2),
            "change_pct": 0.0,
            "direction": "flat",
            "source": "Open Exchange Rates (مرجعي)",
            "source_time": er_data.get("updated_utc", ""),
            "live": True,
        }
    else:
        iran_bourse = {**prev_iran_bourse, "live": False}

    # --- 3. IRANIAN USDT 24/7 PROXY ---
    usdt_proxy = {}
    if nobitex_data:
        usdt_proxy = {**nobitex_data, "source": "Nobitex USDT/IRT"}
    elif wallex_data:
        usdt_proxy = {**wallex_data, "source": "Wallex USDT/TMN"}
    elif "tether" in tgju_data:
        usdt_proxy = {
            "toman": tgju_data["tether"]["toman"],
            "high_toman": tgju_data["tether"]["high_toman"],
            "low_toman": tgju_data["tether"]["low_toman"],
            "change_pct": tgju_data["tether"]["change_pct"],
            "direction": tgju_data["tether"]["direction"],
            "source": "TGJU Tether",
        }
    elif prev_iran.get("usdt_24_7"):
        usdt_proxy = prev_iran["usdt_24_7"]

    # --- 4. IRAQI DINAR (Street / Parallel Market — Baghdad) ---
    prev_iraq = prev.get("iraq", {})
    prev_iraq_street = prev_iraq.get("street", {})
    prev_iraq_official = prev_iraq.get("official", {})

    if "iqd_street" in alssaa_data:
        st_iq = alssaa_data["iqd_street"]
        p100 = st_iq["per_100_usd"]
        iraq_street = {
            "per_100_usd": p100,
            "per_1_usd": st_iq["per_1_usd"],
            "shop_sell_per_100": shafaq_data.get("shop_sell_per_100", round((p100 + 500) / 250) * 250),
            "shop_buy_per_100": shafaq_data.get("shop_buy_per_100", round((p100 - 500) / 250) * 250),
            "erbil_per_100": shafaq_data.get("erbil_per_100"),
            "ref_per_100": st_iq["ref_per_100"],
            "change_pct": st_iq["change_pct"],
            "signed_change_pct": st_iq["signed_change_pct"],
            "direction": st_iq["direction"],
            "source": "بورصة بغداد (الكفاح والحارثية — شبكة الساعة)",
            "source_time": st_iq["fetched_at"],
            "live": True,
        }
    elif shafaq_data:
        iraq_street = {
            "per_100_usd": shafaq_data["per_100_usd"],
            "per_1_usd": shafaq_data["per_1_usd"],
            "shop_sell_per_100": shafaq_data["shop_sell_per_100"],
            "shop_buy_per_100": shafaq_data["shop_buy_per_100"],
            "erbil_per_100": shafaq_data.get("erbil_per_100"),
            "ref_per_100": shafaq_data["ref_per_100"],
            "change_pct": shafaq_data["change_pct"],
            "signed_change_pct": shafaq_data["signed_change_pct"],
            "direction": shafaq_data["direction"],
            "source": "بورصة بغداد (الكفاح والحارثية — شفق نيوز)",
            "source_time": now_iso,
            "live": True,
        }
    elif binance_iqd_data:
        p100 = binance_iqd_data["per_100_usd"]
        iraq_street = {
            "per_100_usd": p100,
            "per_1_usd": binance_iqd_data["per_1_usd"],
            "shop_sell_per_100": binance_iqd_data["buy_per_100"],
            "shop_buy_per_100": binance_iqd_data["sell_per_100"],
            "ref_per_100": prev_iraq_street.get("per_100_usd", p100),
            "change_pct": 0.0,
            "signed_change_pct": 0.0,
            "direction": "flat",
            "source": "Binance P2P USDT/IQD (سوق 24/7)",
            "source_time": now_iso,
            "live": True,
        }
    else:
        iraq_street = {**prev_iraq_street, "live": False}

    # --- 5. IRAQI DINAR (Official — CBI) ---
    if cbi_data:
        iraq_official = {
            "per_1_usd": cbi_data["per_1_usd"],
            "per_100_usd": cbi_data["per_100_usd"],
            "source": "البنك المركزي العراقي (CBI.iq)",
            "source_time": now_iso,
            "live": True,
        }
    elif er_data:
        iraq_official = {
            "per_1_usd": er_data["iqd_per_1_usd"],
            "per_100_usd": er_data["iqd_per_100_usd"],
            "source": "السعر المرجعي (OpenERAPI)",
            "source_time": er_data.get("updated_utc", ""),
            "live": True,
        }
    else:
        iraq_official = {**prev_iraq_official, "live": False}

    # --- 6. COMPUTED ANALYTICS, SPREADS & CROSS RATES ---
    iran_street_val = iran_street.get("toman", 0)
    iran_bourse_val = iran_bourse.get("toman", 0)
    iraq_street_1 = iraq_street.get("per_1_usd", 0)
    iraq_official_1 = iraq_official.get("per_1_usd", 0)

    iran_gap_toman = round(iran_street_val - iran_bourse_val, 2) if (iran_street_val and iran_bourse_val) else 0
    iran_gap_pct = round((iran_gap_toman / iran_bourse_val) * 100, 2) if iran_bourse_val else 0

    iraq_gap_100 = round((iraq_street.get("per_100_usd", 0) - iraq_official.get("per_100_usd", 0))) if (iraq_street_1 and iraq_official_1) else 0
    iraq_gap_pct = round(((iraq_street_1 - iraq_official_1) / iraq_official_1) * 100, 2) if iraq_official_1 else 0

    # Cross rate: 1 IQD -> Toman
    cross_via_usd = round(iran_street_val / iraq_street_1, 2) if (iran_street_val and iraq_street_1) else 0
    direct_iqd_toman = tgju_data.get("iqd_to_toman", {}).get("toman") or prev.get("cross", {}).get("direct_market_iqd_to_toman") or cross_via_usd
    arbitrage_pct = round(((direct_iqd_toman - cross_via_usd) / cross_via_usd) * 100, 2) if (direct_iqd_toman and cross_via_usd) else 0

    # Global indicators (Gold & Brent)
    indicators = prev.get("indicators", {})
    if "gold_oz_usd" in alssaa_data:
        indicators["gold_oz_usd"] = alssaa_data["gold_oz_usd"]
    if "brent_usd" in alssaa_data:
        indicators["brent_usd"] = alssaa_data["brent_usd"]

    run_count = int(prev.get("agent", {}).get("run_count", 0)) + 1
    ok_count = sum(1 for s in sources if s["ok"])

    payload = {
        "schema_version": "1.0",
        "updated_at_utc": now_iso,
        "updated_epoch": int(now_utc.timestamp()),
        "agent": {
            "name": "Sarraf Pulse Autonomous Collector",
            "schedule": "كل 15 دقيقة • 24/7",
            "run_count": run_count,
            "healthy_sources": ok_count,
            "total_sources": len(sources),
            "status": "operational" if ok_count >= 3 else ("degraded" if ok_count >= 1 else "offline"),
            "sources": sources,
        },
        "iran": {
            "street": iran_street,
            "bourse": iran_bourse,
            "usdt_24_7": usdt_proxy,
            "tehran_exchanges": tgju_data.get("tehran_exchanges") or prev_iran.get("tehran_exchanges", []),
            "gap_toman": iran_gap_toman,
            "gap_pct": iran_gap_pct,
        },
        "iraq": {
            "street": iraq_street,
            "official": iraq_official,
            "gap_per_100": iraq_gap_100,
            "gap_pct": iraq_gap_pct,
        },
        "cross": {
            "iqd_to_toman_via_usd": cross_via_usd,
            "direct_market_iqd_to_toman": direct_iqd_toman,
            "per_100k_iqd_via_usd_toman": round(cross_via_usd * 100000),
            "per_100k_iqd_direct_toman": round(direct_iqd_toman * 100000),
            "arbitrage_pct": arbitrage_pct,
        },
        "indicators": indicators,
    }
    return payload


def update_history(payload: dict[str, Any]) -> list[dict[str, Any]]:
    history = load_history()
    point = {
        "t": payload["updated_epoch"],
        "iso": payload["updated_at_utc"],
        "irt_street": payload["iran"]["street"].get("toman"),
        "irt_bourse": payload["iran"]["bourse"].get("toman"),
        "irt_usdt": payload["iran"]["usdt_24_7"].get("toman"),
        "iqd_street_100": payload["iraq"]["street"].get("per_100_usd"),
        "iqd_official_100": payload["iraq"]["official"].get("per_100_usd"),
        "iqd_to_irt": payload["cross"].get("direct_market_iqd_to_toman"),
    }

    # Avoid duplicate timestamps within 60 seconds
    if history and abs(point["t"] - history[-1].get("t", 0)) < 60:
        history[-1] = point
    else:
        history.append(point)

    if len(history) > MAX_HISTORY_POINTS:
        history = history[-MAX_HISTORY_POINTS:]

    return history


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = collect_all()
    history = update_history(payload)

    LATEST_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    print(
        f"[Sarraf Pulse Agent] Updated {payload['updated_at_utc']} | "
        f"IRT Street={payload['iran']['street'].get('toman')} | "
        f"IRT Bourse={payload['iran']['bourse'].get('toman')} | "
        f"IQD Street(100$)={payload['iraq']['street'].get('per_100_usd')} | "
        f"IQD Official(100$)={payload['iraq']['official'].get('per_100_usd')} | "
        f"Sources={payload['agent']['healthy_sources']}/{payload['agent']['total_sources']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
