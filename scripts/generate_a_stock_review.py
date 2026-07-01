from __future__ import annotations

import argparse
import json
import math
import random
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

import requests

try:
    import pandas as pd
    from mootdx.quotes import Quotes
    from stockstats import StockDataFrame
except ImportError:
    pd = None
    Quotes = None
    StockDataFrame = None


ROOT = Path(__file__).resolve().parents[1]
REPORT_DIR = ROOT / "reports"
GUIDE_DIR = ROOT / "designs" / "a-stock-data-guide"
SNAPSHOT_DIR = ROOT / "data" / "snapshots"
TRADE_DATE = datetime.now().strftime("%Y-%m-%d")
TRADE_DATE_COMPACT = TRADE_DATE.replace("-", "")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36"
ZTB_UT = "7eea3edcaed734bea9cbfc24409ed989"
TDX_SERVERS = [
    ("119.97.185.59", 7709),
    ("124.70.133.119", 7709),
    ("116.205.183.150", 7709),
    ("123.60.73.44", 7709),
    ("116.205.163.254", 7709),
    ("121.36.225.169", 7709),
    ("123.60.70.228", 7709),
    ("124.71.9.153", 7709),
    ("110.41.147.114", 7709),
    ("124.71.187.122", 7709),
]


@dataclass
class FetchLog:
    issues: list[str] = field(default_factory=list)

    def warn(self, message: str) -> None:
        print(f"[WARN] {message}")
        self.issues.append(message)


class MarketClient:
    def __init__(self, log: FetchLog) -> None:
        self.log = log
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA})
        self._last_eastmoney = 0.0

    def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        label: str,
        timeout: int = 15,
        retries: int = 2,
        min_interval: float = 0.0,
    ) -> dict[str, Any] | None:
        last_error = ""
        for attempt in range(1, retries + 1):
            if min_interval:
                wait = min_interval - (time.time() - self._last_eastmoney)
                if wait > 0:
                    time.sleep(wait + random.uniform(0.05, 0.2))
            try:
                response = self.session.get(url, params=params, headers=headers, timeout=timeout)
                if "eastmoney.com" in url:
                    self._last_eastmoney = time.time()
                response.raise_for_status()
                return response.json()
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(0.5 * attempt)
        self.log.warn(f"{label} 获取失败：{last_error}")
        return None


def num(value: Any, default: float = 0.0) -> float:
    if value in (None, "", "-"):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fmt(value: Any, digits: int = 2, suffix: str = "") -> str:
    if value in (None, "", "-"):
        return "-"
    try:
        return f"{float(value):.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return escape(str(value))


def pct_class(value: Any) -> str:
    v = num(value)
    if v > 0:
        return "up"
    if v < 0:
        return "down"
    return "flat"


def money_yi(value: Any) -> str:
    return fmt(num(value) / 1e8, 2, "亿")


def parse_tencent_quote(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in text.strip().split(";"):
        if not line.strip() or "=" not in line or '"' not in line:
            continue
        key = line.split("=")[0].split("_")[-1]
        vals = line.split('"')[1].split("~")
        if len(vals) < 45:
            continue
        rows.append(
            {
                "symbol": key,
                "code": key[2:],
                "name": vals[1],
                "close": num(vals[3]),
                "prev_close": num(vals[4]),
                "open": num(vals[5]),
                "change": num(vals[31]),
                "pct": num(vals[32]),
                "high": num(vals[33]),
                "low": num(vals[34]),
                "amount_yuan": num(vals[37]) * 10000,
                "turnover": num(vals[38]),
                "amplitude": num(vals[43]),
                "mcap_yi": num(vals[44]),
                "time": vals[30] if len(vals) > 30 else "",
            }
        )
    return rows


def probe_tdx(ip: str, port: int, timeout: float = 2.0) -> bool:
    import socket

    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def create_tdx_client(log: FetchLog):
    if Quotes is None:
        log.warn("mootdx 未安装，技术指标使用腾讯日 K fallback。")
        return None, None
    for server in TDX_SERVERS:
        if probe_tdx(*server):
            try:
                return Quotes.factory(market="std", server=server), f"{server[0]}:{server[1]}"
            except Exception as exc:
                log.warn(f"mootdx 连接 {server[0]}:{server[1]} 失败：{type(exc).__name__}: {exc}")
    log.warn("所有内置 TDX TCP 服务器不可达，技术指标使用腾讯日 K fallback。")
    return None, None


def tencent_quotes(symbols: list[str], log: FetchLog) -> list[dict[str, Any]]:
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=12)
        r.encoding = "gbk"
        r.raise_for_status()
        return parse_tencent_quote(r.text)
    except Exception as exc:
        log.warn(f"腾讯行情获取失败：{type(exc).__name__}: {exc}")
        return []


def eastmoney_ulist_quote(secids: list[str], log: FetchLog) -> list[dict[str, Any]]:
    if not secids:
        return []
    try:
        r = requests.get(
            "https://push2.eastmoney.com/api/qt/ulist.np/get",
            params={"secids": ",".join(secids), "fields": "f12,f14,f2,f3,f4,f6,f15,f16,f17,f18"},
            headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"},
            timeout=12,
        )
        r.raise_for_status()
        diff = (r.json().get("data") or {}).get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
    except Exception as exc:
        log.warn(f"东财 ulist 行情获取失败：{type(exc).__name__}: {exc}")
        return []
    rows = []
    for secid, item in zip(secids, diff):
        scale = 100
        rows.append(
            {
                "symbol": secid,
                "code": item.get("f12", ""),
                "name": item.get("f14", ""),
                "close": num(item.get("f2")) / scale,
                "prev_close": num(item.get("f18")) / scale,
                "open": num(item.get("f17")) / scale,
                "change": num(item.get("f4")) / scale,
                "pct": num(item.get("f3")) / 100,
                "high": num(item.get("f15")) / scale,
                "low": num(item.get("f16")) / scale,
                "amount_yuan": num(item.get("f6")),
                "turnover": 0,
                "amplitude": ((num(item.get("f15")) - num(item.get("f16"))) / num(item.get("f18")) * 100) if num(item.get("f18")) else 0,
                "mcap_yi": 0,
                "time": "",
            }
        )
    return rows


def tencent_kline(symbol: str, days: int, log: FetchLog) -> list[dict[str, Any]]:
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {"param": f"{symbol},day,,,{days},qfq"}
    try:
        r = requests.get(url, params=params, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"}, timeout=12)
        r.raise_for_status()
        obj = r.json().get("data", {}).get(symbol, {})
        raw = obj.get("qfqday") or obj.get("day") or []
        rows = []
        for item in raw:
            if len(item) >= 6:
                rows.append(
                    {
                        "date": item[0],
                        "open": num(item[1]),
                        "close": num(item[2]),
                        "high": num(item[3]),
                        "low": num(item[4]),
                        "volume": num(item[5]),
                        "amount": num(item[6]) if len(item) > 6 else 0,
                    }
                )
        return rows
    except Exception as exc:
        log.warn(f"腾讯K线 {symbol} 获取失败：{type(exc).__name__}: {exc}")
        return []


def tdx_daily_kline(code: str, tdx: Any, log: FetchLog, offset: int = 80) -> list[dict[str, Any]]:
    if tdx is None:
        return []
    try:
        bars = tdx.bars(symbol=code, frequency=9, offset=offset)
    except Exception as exc:
        log.warn(f"mootdx 日K {code} 获取失败：{type(exc).__name__}: {exc}")
        return []
    if bars is None or bars.empty:
        return []
    rows = []
    for _, item in bars.iterrows():
        rows.append(
            {
                "date": str(item.get("datetime", ""))[:10],
                "open": num(item.get("open")),
                "close": num(item.get("close")),
                "high": num(item.get("high")),
                "low": num(item.get("low")),
                "volume": num(item.get("volume", item.get("vol"))),
                "amount": num(item.get("amount")),
            }
        )
    return rows


def tdx_intraday_summary(code: str, tdx: Any) -> dict[str, Any]:
    if tdx is None:
        return {}
    try:
        bars = tdx.bars(symbol=code, frequency=8, offset=240)
    except Exception:
        return {}
    if bars is None or bars.empty:
        return {}
    frame = bars.copy()
    frame["date_only"] = frame["datetime"].astype(str).str.slice(0, 10)
    latest_date = frame["date_only"].iloc[-1]
    day = frame[frame["date_only"] == latest_date]
    if day.empty:
        return {}
    open_ = num(day["open"].iloc[0])
    close = num(day["close"].iloc[-1])
    high = num(day["high"].max())
    low = num(day["low"].min())
    close_pos = (close - low) / (high - low) if high > low else 0
    if close > open_ and close_pos >= 0.72:
        shape = "分时收高位"
    elif close < open_ and close_pos <= 0.35:
        shape = "分时收低位"
    elif close > open_:
        shape = "分时震荡上行"
    elif close < open_:
        shape = "分时震荡下行"
    else:
        shape = "分时横盘"
    return {
        "date": latest_date,
        "points": len(day),
        "open": open_,
        "close": close,
        "high": high,
        "low": low,
        "close_pos": close_pos,
        "shape": shape,
    }


def eastmoney_trends(client: MarketClient, secid: str, label: str, ndays: int = 3) -> dict[str, Any]:
    data = client.get_json(
        "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
        params={
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
            "iscr": "0",
            "iscca": "0",
            "ndays": str(ndays),
        },
        headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"},
        label=f"{label} {ndays}日分时",
        timeout=12,
        retries=2,
        min_interval=0.2,
    )
    payload = (data or {}).get("data") or {}
    rows = []
    for line in payload.get("trends") or []:
        parts = line.split(",")
        if len(parts) < 8:
            continue
        dt = parts[0]
        rows.append(
            {
                "datetime": dt,
                "date": dt[:10],
                "time": dt[11:16],
                "open": num(parts[1]),
                "close": num(parts[2]),
                "high": num(parts[3]),
                "low": num(parts[4]),
                "volume": num(parts[5]),
                "amount": num(parts[6]),
                "avg": num(parts[7]),
            }
        )
    return {
        "code": payload.get("code", secid),
        "name": payload.get("name", label),
        "secid": secid,
        "pre_price": num(payload.get("prePrice")),
        "rows": rows,
    }


def _group_trend_days(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["date"]].append(row)
    summaries = []
    prev_close = None
    for date in sorted(grouped):
        day = sorted(grouped[date], key=lambda x: x["datetime"])
        if not day:
            continue
        open_ = day[0]["open"]
        close = day[-1]["close"]
        high_row = max(day, key=lambda x: x["high"])
        low_row = min(day, key=lambda x: x["low"])
        high = high_row["high"]
        low = low_row["low"]
        close_pos = (close - low) / (high - low) if high > low else 0
        morning = [x for x in day if x["time"] <= "11:30"]
        afternoon = [x for x in day if x["time"] >= "13:00"]
        morning_pct = ((morning[-1]["close"] / open_ - 1) * 100) if morning and open_ else 0
        afternoon_pct = ((close / afternoon[0]["open"] - 1) * 100) if afternoon and afternoon[0]["open"] else 0
        pct = ((close / prev_close - 1) * 100) if prev_close else ((close / open_ - 1) * 100 if open_ else 0)
        amount = sum(x["amount"] for x in day)
        if high_row["time"] <= "10:30" and close_pos < 0.45:
            shape = "早盘冲高回落"
        elif low_row["time"] <= "10:30" and close_pos > 0.65:
            shape = "探底回升"
        elif afternoon_pct > 0.5 and close_pos > 0.6:
            shape = "午后转强"
        elif afternoon_pct < -0.5 and close_pos < 0.45:
            shape = "午后走弱"
        elif close_pos >= 0.75:
            shape = "收高位承接"
        elif close_pos <= 0.25:
            shape = "收低位偏弱"
        else:
            shape = "区间震荡"
        summaries.append(
            {
                "date": date,
                "open": open_,
                "close": close,
                "high": high,
                "low": low,
                "high_time": high_row["time"],
                "low_time": low_row["time"],
                "close_pos": close_pos,
                "morning_pct": morning_pct,
                "afternoon_pct": afternoon_pct,
                "pct": pct,
                "amount": amount,
                "shape": shape,
                "points": len(day),
            }
        )
        prev_close = close
    return summaries


def three_day_trend_summary(trend: dict[str, Any]) -> dict[str, Any]:
    days = _group_trend_days(trend.get("rows") or [])
    latest = days[-1] if days else {}
    if not days:
        return {
            "name": trend.get("name", ""),
            "secid": trend.get("secid", ""),
            "days": [],
            "label": "分时缺失",
            "three_day_pct": None,
            "close_path": "-",
            "latest": {},
        }
    first_base = days[0]["open"] or days[0]["close"]
    three_day_pct = (days[-1]["close"] / first_base - 1) * 100 if first_base else 0
    closes = [x["close"] for x in days]
    up_days = sum(1 for x in days if x["pct"] > 0)
    if len(days) >= 3 and closes[-1] > closes[0] and up_days >= 2:
        label = "三日震荡上行"
    elif len(days) >= 3 and closes[-1] < closes[0] and up_days <= 1:
        label = "三日震荡下行"
    elif min(closes) and max(closes) / min(closes) - 1 > 0.03:
        label = "三日高波动横盘"
    else:
        label = "三日横盘轮动"
    return {
        "name": trend.get("name", ""),
        "code": trend.get("code", ""),
        "secid": trend.get("secid", ""),
        "days": days,
        "latest": latest,
        "label": label,
        "up_days": up_days,
        "three_day_pct": three_day_pct,
        "close_path": " → ".join(fmt(x["close"], 0) for x in days),
    }


def ema(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    alpha = 2 / (span + 1)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1 - alpha) * out[-1])
    return out


def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    gains = []
    losses = []
    for prev, cur in zip(values[-period - 1 : -1], values[-period:]):
        change = cur - prev
        gains.append(max(change, 0))
        losses.append(max(-change, 0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def technical_summary(klines: list[dict[str, Any]], source: str = "custom") -> dict[str, Any]:
    closes = [row["close"] for row in klines if row["close"]]
    if not closes:
        return {}
    close = closes[-1]
    ma5 = sum(closes[-5:]) / min(5, len(closes))
    ma10 = sum(closes[-10:]) / min(10, len(closes))
    ma20 = sum(closes[-20:]) / min(20, len(closes))
    ema12 = ema(closes, 12)
    ema26 = ema(closes, 26)
    dif = [a - b for a, b in zip(ema12[-len(ema26) :], ema26)]
    dea = ema(dif, 9) if dif else []
    macd = (dif[-1] - dea[-1]) * 2 if dif and dea else None
    five_day_pct = (close / closes[-6] - 1) * 100 if len(closes) >= 6 and closes[-6] else None
    rsi14 = rsi(closes, 14)
    tech_macd = macd
    if pd is not None and StockDataFrame is not None and len(klines) >= 20:
        try:
            frame = pd.DataFrame(klines)
            stock = StockDataFrame.retype(frame[["open", "close", "high", "low", "volume"]].copy())
            tech_macd = float(stock["macd"].iloc[-1])
            rsi14 = float(stock["rsi_14"].iloc[-1])
        except Exception:
            pass
    return {
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "above_ma5": close >= ma5,
        "above_ma20": close >= ma20,
        "rsi14": rsi14,
        "macd": tech_macd,
        "five_day_pct": five_day_pct,
        "source": source,
    }


def intraday_shape(row: dict[str, Any]) -> str:
    high, low, open_, close = row["high"], row["low"], row["open"], row["close"]
    if high <= low:
        return "窄幅震荡"
    close_pos = (close - low) / (high - low)
    if close > open_ and close_pos >= 0.72:
        return "震荡走强/收高位"
    if close < open_ and close_pos <= 0.35:
        return "冲高回落/收低位"
    if close > open_ and close_pos < 0.55:
        return "上涨但承接一般"
    if close < open_ and close_pos > 0.45:
        return "下跌但尾盘回收"
    return "区间震荡"


def eastmoney_clist(
    client: MarketClient,
    fs: str,
    fields: str,
    *,
    label: str,
    pages: int = 80,
    page_size: int = 100,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total = None
    for page in range(1, pages + 1):
        data = client.get_json(
            "https://push2delay.eastmoney.com/api/qt/clist/get",
            params={
                "pn": page,
                "pz": page_size,
                "po": "1",
                "np": "1",
                "fltt": "2",
                "invt": "2",
                "fs": fs,
                "fields": fields,
            },
            headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/", "Accept": "*/*"},
            label=f"{label} page {page}",
            timeout=12,
            retries=2,
            min_interval=0.15,
        )
        if not data:
            break
        payload = data.get("data") or {}
        if total is None:
            total = payload.get("total")
        diff = payload.get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        if not diff:
            break
        rows.extend(diff)
        if total and len(rows) >= int(total):
            break
    return rows


def _fmt_zt_time(value: Any) -> str:
    s = str(value or "").zfill(6)
    if len(s) < 6:
        return ""
    return f"{s[0:2]}:{s[2:4]}:{s[4:6]}"


def em_zt_api(client: MarketClient, endpoint: str, sort: str, date: str) -> list[dict[str, Any]]:
    data = client.get_json(
        f"https://push2ex.eastmoney.com/{endpoint}",
        params={
            "ut": ZTB_UT,
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": 10000,
            "sort": sort,
            "date": date,
        },
        headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"},
        label=f"东财 {endpoint} {date}",
        timeout=12,
        retries=2,
        min_interval=0.25,
    )
    if not data:
        return []
    return (data.get("data") or {}).get("pool") or []


def limit_pools(client: MarketClient, date: str) -> dict[str, list[dict[str, Any]]]:
    zt_raw = em_zt_api(client, "getTopicZTPool", "fbt:asc", date)
    zb_raw = em_zt_api(client, "getTopicZBPool", "fbt:asc", date)
    dt_raw = em_zt_api(client, "getTopicDTPool", "fund:asc", date)
    yzt_raw = em_zt_api(client, "getYesterdayZTPool", "zs:desc", date)

    zt = [
        {
            "code": p.get("c", ""),
            "name": p.get("n", ""),
            "price": num(p.get("p")) / 1000,
            "pct": num(p.get("zdp")),
            "amount": num(p.get("amount")),
            "turnover": num(p.get("hs")),
            "limit_days": int(num(p.get("lbc"))),
            "first_seal": _fmt_zt_time(p.get("fbt")),
            "last_seal": _fmt_zt_time(p.get("lbt")),
            "seal_fund": num(p.get("fund")),
            "break_times": int(num(p.get("zbc"))),
            "industry": p.get("hybk", ""),
            "zt_stat": f'{(p.get("zttj") or {}).get("days", "?")}天{(p.get("zttj") or {}).get("ct", "?")}板',
        }
        for p in zt_raw
    ]
    zb = [
        {
            "code": p.get("c", ""),
            "name": p.get("n", ""),
            "price": num(p.get("p")) / 1000,
            "pct": num(p.get("zdp")),
            "turnover": num(p.get("hs")),
            "first_seal": _fmt_zt_time(p.get("fbt")),
            "break_times": int(num(p.get("zbc"))),
            "amplitude": num(p.get("zf")),
            "speed": num(p.get("zs")),
            "industry": p.get("hybk", ""),
            "zt_stat": f'{(p.get("zttj") or {}).get("days", "?")}天{(p.get("zttj") or {}).get("ct", "?")}板',
        }
        for p in zb_raw
    ]
    dt = [
        {
            "code": p.get("c", ""),
            "name": p.get("n", ""),
            "price": num(p.get("p")) / 1000,
            "pct": num(p.get("zdp")),
            "turnover": num(p.get("hs")),
            "seal_fund": num(p.get("fund")),
            "last_seal": _fmt_zt_time(p.get("lbt")),
            "open_times": int(num(p.get("oc"))),
            "industry": p.get("hybk", ""),
        }
        for p in dt_raw
    ]
    yzt = [
        {
            "code": p.get("c", ""),
            "name": p.get("n", ""),
            "pct": num(p.get("zdp")),
            "amplitude": num(p.get("zf")),
            "turnover": num(p.get("hs")),
            "industry": p.get("hybk", ""),
            "y_limit_days": int(num(p.get("ylbc"))),
            "zt_stat": f'{(p.get("zttj") or {}).get("days", "?")}天{(p.get("zttj") or {}).get("ct", "?")}板',
        }
        for p in yzt_raw
    ]
    return {"zt": zt, "zb": zb, "dt": dt, "yzt": yzt}


def ths_limit_up_pool(date: str, log: FetchLog) -> list[dict[str, Any]]:
    url = "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
    params = {
        "page": 1,
        "limit": 200,
        "field": "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004",
        "filter": "HS,GEM2STAR",
        "order_field": "330324",
        "order_type": "0",
        "date": date,
    }
    try:
        r = requests.get(url, params=params, headers={"User-Agent": UA}, timeout=12)
        r.raise_for_status()
        info = (r.json().get("data") or {}).get("info", [])
    except Exception as exc:
        log.warn(f"同花顺涨停揭秘获取失败：{type(exc).__name__}: {exc}")
        return []
    rows = []
    for item in info:
        first_time = ""
        ft = item.get("first_limit_up_time")
        if ft:
            try:
                first_time = datetime.fromtimestamp(int(ft)).strftime("%H:%M:%S")
            except ValueError:
                first_time = str(ft)
        rows.append(
            {
                "code": item.get("code", ""),
                "name": item.get("name", ""),
                "reason": item.get("reason_type", ""),
                "board_type": item.get("limit_up_type", ""),
                "seal_rate": num(item.get("limit_up_suc_rate"), None),
                "break_times": int(num(item.get("open_num"))),
                "seal_amount": num(item.get("order_amount")),
                "high_days": item.get("high_days", ""),
                "first_time": first_time,
            }
        )
    return rows


def ths_hot_list(log: FetchLog, period: str = "hour") -> list[dict[str, Any]]:
    try:
        r = requests.get(
            "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock",
            params={"stock_type": "a", "type": period, "list_type": "normal"},
            headers={"User-Agent": UA},
            timeout=12,
        )
        r.raise_for_status()
        rows = (r.json().get("data") or {}).get("stock_list") or []
    except Exception as exc:
        log.warn(f"同花顺热榜获取失败：{type(exc).__name__}: {exc}")
        return []
    out = []
    for item in rows:
        tag = item.get("tag") or {}
        out.append(
            {
                "rank": item.get("order"),
                "code": item.get("code", ""),
                "name": item.get("name", ""),
                "heat": item.get("rate"),
                "pct": num(item.get("rise_and_fall")),
                "rank_chg": item.get("hot_rank_chg"),
                "concepts": tag.get("concept_tag") or [],
                "tag": tag.get("popularity_tag", ""),
            }
        )
    return out


def market_breadth(all_a: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [x for x in all_a if x.get("f3") not in (None, "-", "")]
    up = sum(1 for x in valid if num(x.get("f3")) > 0)
    down = sum(1 for x in valid if num(x.get("f3")) < 0)
    flat = sum(1 for x in valid if num(x.get("f3")) == 0)
    big_up = sum(1 for x in valid if num(x.get("f3")) >= 5)
    big_down = sum(1 for x in valid if num(x.get("f3")) <= -5)
    amount = sum(num(x.get("f6")) for x in valid)
    return {
        "total": len(valid),
        "up": up,
        "down": down,
        "flat": flat,
        "big_up": big_up,
        "big_down": big_down,
        "amount_yuan": amount,
        "up_ratio": up / len(valid) * 100 if valid else 0,
    }


def limit_sentiment(pools: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    zt, zb, dt, yzt = pools["zt"], pools["zb"], pools["dt"], pools["yzt"]
    ladder = Counter(s["limit_days"] for s in zt)
    promoted = sum(1 for s in yzt if s["pct"] >= 9.8)
    return {
        "zt_count": len(zt),
        "zb_count": len(zb),
        "dt_count": len(dt),
        "break_rate": len(zb) / (len(zt) + len(zb)) * 100 if zt or zb else 0,
        "max_height": max((s["limit_days"] for s in zt), default=0),
        "ladder": dict(sorted(ladder.items())),
        "yzt_count": len(yzt),
        "yzt_promoted": promoted,
        "promotion_rate": promoted / len(yzt) * 100 if yzt else 0,
    }


def industry_summary(industry_rows: list[dict[str, Any]], zt_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    zt_by_industry = Counter(row.get("industry") or "未知" for row in zt_rows)
    rows = []
    for idx, item in enumerate(sorted(industry_rows, key=lambda x: num(x.get("f3")), reverse=True), start=1):
        up_count = num(item.get("f104"))
        down_count = num(item.get("f105"))
        breadth_score = up_count / (up_count + down_count) * 100 if up_count + down_count else 0
        zt_count = zt_by_industry.get(item.get("f14", ""), 0)
        strength = num(item.get("f3")) + zt_count * 0.8 + breadth_score / 50
        rows.append(
            {
                "rank": idx,
                "name": item.get("f14", ""),
                "code": item.get("f12", ""),
                "change_pct": num(item.get("f3")),
                "amount": num(item.get("f6")),
                "turnover": num(item.get("f8")),
                "up_count": int(up_count),
                "down_count": int(down_count),
                "leader": item.get("f128") or "",
                "leader_code": item.get("f140") or "",
                "leader_change": num(item.get("f136")),
                "zt_count": zt_count,
                "score": strength,
            }
        )
    return rows


def board_trend_rows(
    client: MarketClient,
    boards: list[dict[str, Any]],
    board_type: str,
    limit: int,
) -> list[dict[str, Any]]:
    out = []
    seen = set()
    for board in boards:
        code = board.get("code")
        name = board.get("name")
        if not code or code in seen:
            continue
        seen.add(code)
        trend = eastmoney_trends(client, f"90.{code}", str(name), ndays=3)
        summary = three_day_trend_summary(trend)
        out.append(
            {
                "type": board_type,
                "name": name,
                "code": code,
                "change_pct": board.get("change_pct"),
                "amount": board.get("amount"),
                "zt_count": board.get("zt_count", 0),
                "leader": board.get("leader", ""),
                "trend": summary,
            }
        )
        if len(out) >= limit:
            break
    return out


def stock_symbol(code: str) -> str:
    return ("sh" if code.startswith(("6", "9")) else "bj" if code.startswith(("8", "4")) else "sz") + code


def enrich_stock_technicals(
    rows: list[dict[str, Any]],
    log: FetchLog,
    tdx: Any,
    limit: int = 12,
) -> list[dict[str, Any]]:
    out = []
    for row in rows[:limit]:
        code = row.get("code") or row.get("f12")
        if not code:
            continue
        kl = tdx_daily_kline(code, tdx, log, offset=80)
        source = "mootdx+stockstats" if kl else "腾讯K线fallback"
        if not kl:
            kl = tencent_kline(stock_symbol(code), 80, log)
        tech = technical_summary(kl, source=source)
        intraday = tdx_intraday_summary(code, tdx)
        out.append({**row, "technical": tech, "intraday": intraday, "kline": kl[-8:]})
        time.sleep(0.05)
    return out


def choose_review_stocks(
    all_a: list[dict[str, Any]],
    zt: list[dict[str, Any]],
    zb: list[dict[str, Any]],
    ths_reasons: list[dict[str, Any]],
    log: FetchLog,
    tdx: Any,
) -> dict[str, Any]:
    reason_map = {x["code"]: x for x in ths_reasons if x.get("code")}
    capacity = []
    for item in sorted(all_a, key=lambda x: num(x.get("f6")), reverse=True):
        pct = num(item.get("f3"))
        if pct > 0 and not str(item.get("f14", "")).startswith(("*ST", "ST")):
            capacity.append(
                {
                    "code": item.get("f12", ""),
                    "name": item.get("f14", ""),
                    "pct": pct,
                    "amount": num(item.get("f6")),
                    "turnover": num(item.get("f8")),
                    "reason": "大成交容量票，资金参与度高",
                }
            )
        if len(capacity) >= 8:
            break
    abnormal = []
    for item in sorted(zt, key=lambda x: (x["limit_days"], x["amount"]), reverse=True):
        extra = reason_map.get(item["code"], {})
        abnormal.append({**item, "reason": extra.get("reason") or item.get("industry") or "涨停池异动"})
        if len(abnormal) >= 8:
            break
    success = []
    for item in sorted(zt, key=lambda x: (x["limit_days"], x["amount"]), reverse=True):
        if item["limit_days"] >= 2 or item["amount"] >= 1e9:
            extra = reason_map.get(item["code"], {})
            success.append({**item, "reason": extra.get("reason") or item.get("industry") or ""})
        if len(success) >= 3:
            break
    if len(success) < 3:
        for item in zt:
            if item not in success:
                extra = reason_map.get(item["code"], {})
                success.append({**item, "reason": extra.get("reason") or item.get("industry") or ""})
            if len(success) >= 3:
                break
    failures_by_industry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in zb:
        failures_by_industry[item.get("industry", "")].append(item)
    pairs = []
    for item in success:
        failures = sorted(failures_by_industry.get(item.get("industry", ""), []), key=lambda x: x["amplitude"], reverse=True)
        pairs.append({"success": item, "failures": failures[:2]})
    return {
        "capacity": enrich_stock_technicals(capacity, log, tdx, 8),
        "abnormal": enrich_stock_technicals(abnormal, log, tdx, 8),
        "trend_pairs": [
            {
                "success": enrich_stock_technicals([pair["success"]], log, tdx, 1)[0],
                "failures": enrich_stock_technicals(pair["failures"], log, tdx, 2),
            }
            for pair in pairs
            if pair["success"]
        ],
    }


def weekly_limit_counts(client: MarketClient, dates: list[str]) -> list[dict[str, Any]]:
    rows = []
    for date in dates:
        pools = limit_pools(client, date.replace("-", ""))
        s = limit_sentiment(pools)
        rows.append(
            {
                "date": date,
                "zt_count": s["zt_count"],
                "zb_count": s["zb_count"],
                "dt_count": s["dt_count"],
                "break_rate": s["break_rate"],
                "max_height": s["max_height"],
            }
        )
    return rows


def sohu_market_breadth_history(log: FetchLog, limit: int = 5) -> list[dict[str, Any]]:
    try:
        r = requests.get("https://q.stock.sohu.com/cn/zdt.shtml", headers={"User-Agent": UA}, timeout=12)
        r.raise_for_status()
        text = r.content.decode("utf-8", "ignore")
    except Exception as exc:
        log.warn(f"搜狐市场总貌历史获取失败：{type(exc).__name__}: {exc}")
        return []
    table_start = text.find('<div class="data-table"')
    if table_start >= 0:
        text = text[table_start:]
    rows = []
    current_year = TRADE_DATE[:4]
    for block in re.findall(r"<tr>(.*?)</tr>", text, flags=re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", block, flags=re.S)
        if len(cells) < 14:
            continue

        def clean(cell: str) -> str:
            cell = re.sub(r"<[^>]+>", " ", cell)
            cell = re.sub(r"\s+", " ", cell)
            return cell.strip().replace("\ufeff", "")

        vals = [clean(c) for c in cells]
        if not re.match(r"\d{2}/\d{2}", vals[0]):
            continue
        date = f"{current_year}-{vals[0][:2]}-{vals[0][3:5]}"
        sh_up, sh_flat, sh_down = int(num(vals[5])), int(num(vals[6])), int(num(vals[7]))
        sz_up, sz_flat, sz_down = int(num(vals[8])), int(num(vals[9])), int(num(vals[10]))
        bj_up, bj_flat, bj_down = int(num(vals[11])), int(num(vals[12])), int(num(vals[13]))
        rows.append(
            {
                "date": date,
                "limit_up": int(num(vals[1])),
                "limit_down": int(num(vals[2])),
                "halted": int(num(vals[3])),
                "amount_yi": num(vals[4]),
                "up": sh_up + sz_up + bj_up,
                "flat": sh_flat + sz_flat + bj_flat,
                "down": sh_down + sz_down + bj_down,
                "sh_up": sh_up,
                "sz_up": sz_up,
                "bj_up": bj_up,
            }
        )
        if len(rows) >= limit:
            break
    return rows


def collect_snapshot() -> dict[str, Any]:
    log = FetchLog()
    client = MarketClient(log)
    tdx, tdx_server = create_tdx_client(log)

    index_symbols = ["sh000001", "sz399001", "sz399006", "sh000688"]
    index_secids = {
        "sh000001": "1.000001",
        "sz399001": "0.399001",
        "sz399006": "0.399006",
        "sh000688": "1.000688",
        "47.800005": "47.800005",
    }
    index_quotes = tencent_quotes(index_symbols, log)
    index_quotes.extend(eastmoney_ulist_quote(["47.800005"], log))
    index_klines = {symbol: tencent_kline(symbol, 80, log) for symbol in index_symbols}
    index_intraday = {}
    for quote_symbol in index_secids:
        trend = eastmoney_trends(client, index_secids[quote_symbol], quote_symbol, ndays=3)
        index_intraday[quote_symbol] = three_day_trend_summary(trend)
    for quote in index_quotes:
        quote["shape"] = intraday_shape(quote)
        quote["technical"] = technical_summary(index_klines.get(quote["symbol"], []), source="腾讯指数K线+stockstats")
        quote["intraday_trend"] = index_intraday.get(quote["symbol"], {})

    industry_rows = eastmoney_clist(
        client,
        "m:90+t:2",
        "f2,f3,f4,f6,f8,f12,f13,f14,f104,f105,f128,f136,f140,f141,f207",
        label="东财行业板块",
        pages=6,
    )
    concept_rows = eastmoney_clist(
        client,
        "m:90+t:3",
        "f2,f3,f4,f6,f8,f12,f13,f14,f104,f105,f128,f136,f140,f141,f207",
        label="东财概念板块",
        pages=6,
    )
    all_a = eastmoney_clist(
        client,
        "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
        "f2,f3,f4,f5,f6,f8,f12,f14,f15,f16,f17,f18,f20,f21,f22,f23,f24,f25",
        label="东财全A列表",
        pages=80,
    )
    pools = limit_pools(client, TRADE_DATE_COMPACT)
    ths_limit = ths_limit_up_pool(TRADE_DATE_COMPACT, log)
    ths_hot = ths_hot_list(log)
    industries = industry_summary(industry_rows, pools["zt"])
    concepts = industry_summary(concept_rows, pools["zt"])
    breadth = market_breadth(all_a)
    sentiment = limit_sentiment(pools)
    review_stocks = choose_review_stocks(all_a, pools["zt"], pools["zb"], ths_limit, log, tdx)
    main_industry_trends = board_trend_rows(client, sorted(industries, key=lambda x: x["score"], reverse=True), "行业", 6)
    main_concept_trends = board_trend_rows(client, sorted(concepts, key=lambda x: x["score"], reverse=True), "题材", 6)

    trading_dates = [row["date"] for row in index_klines.get("sh000001", [])][-5:]
    weekly_counts = weekly_limit_counts(client, trading_dates)
    market_breadth_history = sohu_market_breadth_history(log, limit=5)

    snapshot = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "trade_date": TRADE_DATE,
        "repo": {
            "url": "https://github.com/simonlin1212/a-stock-data",
            "version": "3.3.0",
            "commit": "bcda405 feat: 新增打板/ETF期权/舆情互动三层",
        },
        "data_environment": {
            "tdx_server": tdx_server,
            "stockstats": StockDataFrame is not None,
            "pandas": getattr(pd, "__version__", None) if pd is not None else None,
        },
        "indices": index_quotes,
        "index_intraday_trends": index_intraday,
        "index_klines": index_klines,
        "breadth": breadth,
        "industries": industries,
        "concepts": concepts,
        "main_board_intraday_trends": main_industry_trends + main_concept_trends,
        "limit_pools": pools,
        "sentiment": sentiment,
        "ths_limit_reasons": ths_limit,
        "ths_hot": ths_hot,
        "review_stocks": review_stocks,
        "weekly": {"dates": trading_dates, "limit_counts": weekly_counts},
        "market_breadth_history": market_breadth_history,
        "access_issues": log.issues,
    }
    return snapshot


def table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{escape(str(h))}</th>" for h in headers)
    body = []
    for row in rows:
        body.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def badge(text: str, cls: str = "") -> str:
    return f'<span class="badge {cls}">{escape(str(text))}</span>'


def render_stock_rows(rows: list[dict[str, Any]]) -> list[list[str]]:
    rendered = []
    for row in rows:
        tech = row.get("technical") or {}
        intraday = row.get("intraday") or {}
        tech_text = "MA5上方" if tech.get("above_ma5") else "MA5下方" if tech else "-"
        if intraday.get("shape"):
            tech_text += f"<br><small>{escape(intraday['shape'])} / 低点 {fmt(intraday.get('low'), 2)}</small>"
        if tech.get("source"):
            tech_text += f"<br><small>{escape(tech['source'])}</small>"
        rendered.append(
            [
                f"{escape(row.get('name', '') or row.get('f14', ''))}<br><small>{escape(row.get('code', '') or row.get('f12', ''))}</small>",
                f'<span class="{pct_class(row.get("pct", row.get("f3")))}">{fmt(row.get("pct", row.get("f3")), 2, "%")}</span>',
                money_yi(row.get("amount", row.get("f6"))),
                fmt(row.get("turnover", row.get("f8")), 2, "%"),
                fmt(tech.get("five_day_pct"), 2, "%") if tech else "-",
                tech_text,
                escape(str(row.get("reason", "")))[:80],
            ]
        )
    return rendered


def stock_period_pct(klines: list[dict[str, Any]], days: int) -> float | None:
    if len(klines) <= days:
        return None
    close = num(klines[-1].get("close"))
    base = num(klines[-days - 1].get("close"))
    if not close or not base:
        return None
    return (close / base - 1) * 100


def kline_close_pos(row: dict[str, Any]) -> float | None:
    high = num(row.get("high"))
    low = num(row.get("low"))
    close = num(row.get("close"))
    if high <= low:
        return None
    return (close - low) / (high - low)


def kline_trace_tags(row: dict[str, Any], prev: dict[str, Any] | None, pct: float | None) -> str:
    open_ = num(row.get("open"))
    close = num(row.get("close"))
    high = num(row.get("high"))
    low = num(row.get("low"))
    close_pos = kline_close_pos(row)
    tags = []
    if pct is not None:
        if pct >= 9.5:
            tags.append("涨停/强势长阳")
        elif pct >= 5:
            tags.append("强阳推进")
        elif pct <= -7:
            tags.append("大跌回撤")
        elif pct <= -3:
            tags.append("短线回撤")
    if close_pos is not None:
        if close_pos >= 0.75:
            tags.append("收近高位")
        elif close_pos <= 0.25:
            tags.append("收近低位")
    if prev:
        prev_high = num(prev.get("high"))
        prev_low = num(prev.get("low"))
        if prev_high and close > prev_high:
            tags.append("突破前高")
        if prev_low and low < prev_low and close > open_:
            tags.append("下探回收")
    return "、".join(tags[:3]) or "正常波动"


def stock_traceback_rows(stock: dict[str, Any]) -> list[list[str]]:
    rows = stock.get("kline") or []
    rendered = []
    prev = None
    for row in rows[-8:]:
        close = num(row.get("close"))
        open_ = num(row.get("open"))
        high = num(row.get("high"))
        low = num(row.get("low"))
        prev_close = num(prev.get("close")) if prev else 0
        pct = (close / prev_close - 1) * 100 if close and prev_close else None
        base = prev_close or open_
        amplitude = ((high - low) / base * 100) if high and low and base else None
        close_pos = kline_close_pos(row)
        amount = num(row.get("amount"))
        rendered.append(
            [
                escape(str(row.get("date", "-"))),
                f'<span class="{pct_class(pct)}">{fmt(pct, 2, "%")}</span>' if pct is not None else "-",
                fmt(close, 2),
                fmt(amplitude, 2, "%"),
                fmt(close_pos * 100, 0, "%") if close_pos is not None else "-",
                money_yi(amount) if amount else "-",
                escape(kline_trace_tags(row, prev, pct)),
            ]
        )
        prev = row
    return rendered or [["-", "-", "-", "-", "-", "-", "无有效日 K 样本"]]


def stock_failure_compare_rows(success: dict[str, Any], failures: list[dict[str, Any]]) -> list[list[str]]:
    stocks = [("成功样本", success)] + [("失败样本", item) for item in failures[:2]]
    success_breaks = num(success.get("break_times"))
    success_five_day = stock_period_pct(success.get("kline") or [], 5)
    rendered = []
    for result, row in stocks:
        tech = row.get("technical") or {}
        intraday = row.get("intraday") or {}
        five_day = stock_period_pct(row.get("kline") or [], 5)
        three_day = stock_period_pct(row.get("kline") or [], 3)
        note = "封板成功并站上 MA5" if result == "成功样本" and tech.get("above_ma5") else "封板成功但仍需次日确认" if result == "成功样本" else "同板块未封住涨停"
        if result == "失败样本":
            if num(row.get("break_times")) > success_breaks:
                note = "炸板次数高于成功票"
            elif five_day is not None and success_five_day is not None and five_day < success_five_day:
                note = "5日强度弱于成功票"
            elif tech and not tech.get("above_ma5"):
                note = "未站稳 MA5"
        rendered.append(
            [
                f"{escape(row.get('name', '') or row.get('f14', ''))}<br><small>{escape(row.get('code', '') or row.get('f12', ''))}</small>",
                result,
                escape(str(row.get("reason") or row.get("industry") or "-"))[:40],
                f'<span class="{pct_class(row.get("pct", row.get("f3")))}">{fmt(row.get("pct", row.get("f3")), 2, "%")}</span>',
                str(int(num(row.get("break_times")))) if row.get("break_times") is not None else "-",
                fmt(row.get("amplitude"), 2, "%") if row.get("amplitude") is not None else "-",
                f"{fmt(three_day, 2, '%')} / {fmt(five_day, 2, '%')}",
                "MA5上方" if tech.get("above_ma5") else "MA5下方" if tech else "-",
                f"{escape(intraday.get('shape', '-'))} / 低点 {fmt(intraday.get('low'), 2)}" if intraday else "-",
                escape(note),
            ]
        )
    if len(rendered) == 1:
        rendered.append(["-", "失败样本", "无有效失败对比样本", "-", "-", "-", "-", "-", "-", "需继续积累同板块炸板样本"])
    return rendered


def render_index_intraday_rows(indices: list[dict[str, Any]]) -> list[list[str]]:
    rows = []
    for item in indices:
        trend = item.get("intraday_trend") or {}
        latest = trend.get("latest") or {}
        rows.append(
            [
                escape(item.get("name", "")),
                f'<span class="{pct_class(latest.get("pct"))}">{fmt(latest.get("pct"), 2, "%")}</span>',
                escape(latest.get("shape", "-")),
                f'{escape(str(latest.get("low_time", "-")))} / {escape(str(latest.get("high_time", "-")))}',
                f'{fmt(latest.get("morning_pct"), 2, "%")} / {fmt(latest.get("afternoon_pct"), 2, "%")}',
                fmt(num(latest.get("close_pos")) * 100, 0, "%") if latest else "-",
                escape(trend.get("label", "-")),
                f'<span class="{pct_class(trend.get("three_day_pct"))}">{fmt(trend.get("three_day_pct"), 2, "%")}</span>',
                escape(trend.get("close_path", "-")),
            ]
        )
    return rows


def render_board_intraday_rows(boards: list[dict[str, Any]]) -> list[list[str]]:
    rows = []
    for item in boards:
        trend = item.get("trend") or {}
        latest = trend.get("latest") or {}
        rows.append(
            [
                escape(item.get("type", "")),
                f"{escape(str(item.get('name', '')))}<br><small>{escape(str(item.get('code', '')))}</small>",
                f'<span class="{pct_class(item.get("change_pct"))}">{fmt(item.get("change_pct"), 2, "%")}</span>',
                money_yi(item.get("amount")),
                str(item.get("zt_count", 0)),
                escape(latest.get("shape", "-")),
                f'{escape(str(latest.get("low_time", "-")))} / {escape(str(latest.get("high_time", "-")))}',
                f'{fmt(latest.get("morning_pct"), 2, "%")} / {fmt(latest.get("afternoon_pct"), 2, "%")}',
                escape(trend.get("label", "-")),
                f'<span class="{pct_class(trend.get("three_day_pct"))}">{fmt(trend.get("three_day_pct"), 2, "%")}</span>',
                escape(trend.get("close_path", "-")),
                escape(str(item.get("leader", ""))),
            ]
        )
    return rows


def render_emotion_history_rows(weekly_counts: list[dict[str, Any]], breadth_history: list[dict[str, Any]]) -> list[list[str]]:
    by_pool = {x["date"]: x for x in weekly_counts}
    hist = sorted(breadth_history, key=lambda x: x["date"])
    rows = []
    prev_up = None
    prev_limit = None
    for item in hist:
        pool = by_pool.get(item["date"], {})
        up_delta = item["up"] - prev_up if prev_up is not None else None
        limit_delta = item["limit_up"] - prev_limit if prev_limit is not None else None
        rows.append(
            [
                escape(item["date"]),
                str(pool.get("zt_count", "-")),
                str(pool.get("zb_count", "-")),
                fmt(pool.get("break_rate"), 1, "%") if pool else "-",
                str(item["limit_up"]),
                f'<span class="{pct_class(limit_delta)}">{fmt(limit_delta, 0)}</span>' if limit_delta is not None else "-",
                str(item["up"]),
                f'<span class="{pct_class(up_delta)}">{fmt(up_delta, 0)}</span>' if up_delta is not None else "-",
                str(item["down"]),
                fmt(item["amount_yi"], 2, "亿"),
            ]
        )
        prev_up = item["up"]
        prev_limit = item["limit_up"]
    return rows


def render_daily_report(snapshot: dict[str, Any]) -> str:
    sentiment = snapshot["sentiment"]
    breadth = snapshot["breadth"]
    industries = snapshot["industries"]
    top_industries = sorted(industries, key=lambda x: x["score"], reverse=True)[:10]
    weak_industries = sorted(industries, key=lambda x: x["change_pct"])[:8]
    indices = snapshot["indices"]
    board_intraday = snapshot.get("main_board_intraday_trends") or []
    access_issues = snapshot["access_issues"]
    env = snapshot.get("data_environment") or {}

    core = "情绪强修复，指数分化"
    if sentiment["break_rate"] > 35:
        core = "高热度中有分歧"
    if breadth["down"] > breadth["up"] * 1.2:
        core = "指数强于个股"

    index_rows = []
    for item in indices:
        tech = item.get("technical") or {}
        tech_text = (
            f'MA5 {"上" if tech.get("above_ma5") else "下"} / RSI {fmt(tech.get("rsi14"), 1)} / MACD {fmt(tech.get("macd"), 2)}'
            if tech
            else "分时/行情源"
        )
        index_rows.append(
            [
                escape(item["name"]),
                fmt(item["close"], 2),
                f'<span class="{pct_class(item["pct"])}">{fmt(item["pct"], 2, "%")}</span>',
                money_yi(item["amount_yuan"]),
                fmt(item["amplitude"], 2, "%"),
                escape(item["shape"]),
                tech_text,
            ]
        )

    industry_rows = [
        [
            str(i + 1),
            escape(x["name"]),
            f'<span class="{pct_class(x["change_pct"])}">{fmt(x["change_pct"], 2, "%")}</span>',
            money_yi(x["amount"]),
            fmt(x["turnover"], 2, "%"),
            str(x["zt_count"]),
            f'{x["up_count"]}/{x["down_count"]}',
            escape(x["leader"]),
        ]
        for i, x in enumerate(top_industries)
    ]
    weak_rows = [
        [
            str(i + 1),
            escape(x["name"]),
            f'<span class="{pct_class(x["change_pct"])}">{fmt(x["change_pct"], 2, "%")}</span>',
            money_yi(x["amount"]),
            f'{x["up_count"]}/{x["down_count"]}',
            escape(x["leader"]),
        ]
        for i, x in enumerate(weak_industries)
    ]

    ladder = " / ".join(f"{k}板:{v}家" for k, v in sentiment["ladder"].items()) or "-"
    risks = []
    if sentiment["break_rate"] >= 25:
        risks.append(f"炸板率 {fmt(sentiment['break_rate'], 1, '%')}，说明追高资金分歧不低。")
    if sentiment["zt_count"] >= 120:
        risks.append(f"涨停 {sentiment['zt_count']} 家，情绪偏热，次日要防高潮后分歧。")
    if breadth["big_down"] > 100:
        risks.append(f"跌幅超过 5% 个股 {breadth['big_down']} 家，亏钱效应没有完全消失。")
    if any(x["change_pct"] < -1 for x in weak_industries[:3]):
        risks.append(f"弱势方向仍有板块跌幅超过 1%，轮动里存在局部退潮。")
    risks = risks[:4] or ["暂无明显系统性风险信号，但缺少分时和逐笔数据，不能确认尾盘资金行为。"]

    obs = [
        f"情绪：若涨停维持在 100 家以上且炸板率低于 25%，说明修复继续；若炸板率升至 35% 以上，说明分歧扩大。",
        f"宽度：若上涨家数继续超过下跌家数且 >5% 个股维持高位，说明赚钱效应扩散；反之说明局部抱团。",
        f"指数：上证若继续站上 MA5，指数环境偏支持；若跌回 MA5 下方且成交缩小，反弹质量下降。",
        f"板块：观察 {escape(top_industries[0]['name']) if top_industries else '强势板块'} 涨停家数和领涨股反馈，强则主线延续，弱则转轮动。",
    ]

    trend_cards = []
    for pair in snapshot["review_stocks"]["trend_pairs"][:3]:
        s = pair["success"]
        tech = s.get("technical") or {}
        fails = pair.get("failures") or []
        fail_text = "本板块无有效失败对比样本。"
        if fails:
            bits = []
            for f in fails:
                bits.append(
                    f"{escape(f.get('name',''))}：炸板{f.get('break_times',0)}次，振幅{fmt(f.get('amplitude'),2,'%')}，收盘涨幅{fmt(f.get('pct'),2,'%')}"
                )
            fail_text = "；".join(bits)
        traceback = table(["日期", "涨跌", "收盘", "振幅", "收盘位置", "成交额", "回溯标记"], stock_traceback_rows(s))
        compare = table(
            ["股票", "样本", "行业/题材", "当日涨跌", "炸板", "振幅", "3日/5日", "MA5", "日内承接", "差异提示"],
            stock_failure_compare_rows(s, fails),
        )
        trend_cards.append(
            f"""
            <section class="trend-card">
              <h4>{escape(s.get('name',''))} <small>{escape(s.get('code',''))}</small></h4>
              <p>启动观察：今日进入涨停池，{escape(s.get('zt_stat',''))}，首次封板 {escape(s.get('first_seal',''))}，封单 {money_yi(s.get('seal_fund'))}，题材/行业为 {escape(s.get('reason') or s.get('industry',''))}。</p>
              <p>量价验证：近 5 日涨跌幅 {fmt(tech.get('five_day_pct'),2,'%')}，收盘位于 {'MA5 上方' if tech.get('above_ma5') else 'MA5 下方'}，日内炸板 {s.get('break_times',0)} 次；技术源为 {escape(tech.get('source','-'))}。</p>
              <p>失败对比：{fail_text}</p>
              <h5>逐日回溯</h5>
              {traceback}
              <h5>同板块失败票对比</h5>
              {compare}
              <p class="verify">明日验证：继续封板或强于板块说明趋势延续；若跌破今日最低/回落到 MA5 下方，短线启动失败概率上升。</p>
            </section>
            """
        )

    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{TRADE_DATE} A股日度复盘测试</title>
  <link rel="stylesheet" href="../designs/a-stock-data-guide/report.css">
</head>
<body>
  <main class="page">
    <header class="hero">
      <div>
        <p class="eyebrow">a-stock-data × 盘后复盘 Skill · 测试报告</p>
        <h1>{TRADE_DATE} A股日度复盘</h1>
        <p>昨日观察点校准：本次为首次测试，没有昨日观察点可校准。</p>
      </div>
      <div class="hero-metric">
        <span>核心结论</span>
        <strong>{escape(core)}</strong>
      </div>
    </header>

    <section class="metric-grid">
      <div><span>涨停</span><strong>{sentiment['zt_count']}</strong></div>
      <div><span>炸板率</span><strong>{fmt(sentiment['break_rate'], 1, '%')}</strong></div>
      <div><span>最高连板</span><strong>{sentiment['max_height']}</strong></div>
      <div><span>上涨/下跌</span><strong>{breadth['up']} / {breadth['down']}</strong></div>
      <div><span>&gt;5% / &lt;-5%</span><strong>{breadth['big_up']} / {breadth['big_down']}</strong></div>
      <div><span>全A成交额</span><strong>{money_yi(breadth['amount_yuan'])}</strong></div>
    </section>

    <section>
      <h2>一、市场整体状态</h2>
      {table(["指数", "收盘", "涨跌幅", "成交额", "振幅", "分时结构", "技术状态"], index_rows)}
      <p class="note">判断：指数端不完全同步，日内结构以收盘位置粗分；指数技术使用腾讯指数 K 线，个股技术优先使用 mootdx + stockstats。</p>
      <h3>重点指数日内分时与 3 日小趋势</h3>
      {table(["指数", "当日分时涨跌", "日内结构", "低/高点时间", "午前/午后", "收盘位置", "3日趋势", "3日涨跌", "3日收盘路径"], render_index_intraday_rows(indices))}
      <p class="note">分时来自东财 trends2，3 日路径按分钟线聚合到每日收盘；收盘位置越接近 100%，说明越靠近日内高位收盘。</p>
    </section>

    <section>
      <h2>二、市场情绪</h2>
      <p>今日涨停 {sentiment['zt_count']} 家、炸板 {sentiment['zb_count']} 家、跌停 {sentiment['dt_count']} 家；昨日涨停池 {sentiment['yzt_count']} 家，今日继续涨停约 {sentiment['yzt_promoted']} 家，晋级率 {fmt(sentiment['promotion_rate'], 1, '%')}。连板梯队：{escape(ladder)}。</p>
      <p>赚钱效应验证：上涨 {breadth['up']} 家，下跌 {breadth['down']} 家，涨幅超过 5% 的个股 {breadth['big_up']} 家，跌幅超过 5% 的个股 {breadth['big_down']} 家。</p>
      <h3>连续 5 日情绪变化</h3>
      {table(["日期", "东财涨停池", "炸板", "炸板率", "搜狐涨停", "涨停变化", "上涨家数", "上涨变化", "下跌家数", "成交额"], render_emotion_history_rows(snapshot["weekly"]["limit_counts"], snapshot.get("market_breadth_history") or []))}
      <p class="note">东财涨停池用于打板情绪，搜狐市场总貌用于连续上涨家数变化；两者统计口径不同，因此分列展示。</p>
    </section>

    <section>
      <h2>三、板块强度</h2>
      {table(["排名", "板块", "涨跌幅", "成交额", "换手", "涨停数", "涨/跌家数", "领涨"], industry_rows)}
      <h3>弱势方向</h3>
      {table(["排名", "板块", "涨跌幅", "成交额", "涨/跌家数", "领涨"], weak_rows)}
      <h3>主线行业/题材日内分时与 3 日小趋势</h3>
      {table(["类型", "板块", "当日涨跌", "成交额", "涨停数", "日内结构", "低/高点时间", "午前/午后", "3日趋势", "3日涨跌", "3日收盘路径", "领涨"], render_board_intraday_rows(board_intraday))}
      <p class="note">强度评分 = 板块涨跌幅 + 涨停数量 + 板块内上涨占比。它是复盘排序工具，不是交易信号。</p>
    </section>

    <section>
      <h2>四、个股样本</h2>
      <h3>主线容量票</h3>
      {table(["股票", "涨跌幅", "成交额", "换手", "5日", "K线", "入选原因"], render_stock_rows(snapshot["review_stocks"]["capacity"]))}
      <h3>异动观察票</h3>
      {table(["股票", "涨跌幅", "成交额", "换手", "5日", "K线", "题材/原因"], render_stock_rows(snapshot["review_stocks"]["abnormal"]))}
    </section>

    <section>
      <h2>五、强趋势股启动回溯</h2>
      <p class="note">本轮使用 mootdx 日 K/分钟 K + stockstats 技术指标 + 东财涨停/炸板池做回溯；逐笔成交和资金流连续性仍未纳入。</p>
      {''.join(trend_cards)}
    </section>

    <section>
      <h2>六、风险提示</h2>
      <ul>{''.join(f'<li>{escape(r)}</li>' for r in risks)}</ul>
    </section>

    <section>
      <h2>七、明日观察清单</h2>
      <ol>{''.join(f'<li>{o}</li>' for o in obs)}</ol>
    </section>

    <section>
      <h2>数据访问问题</h2>
      <p>数据环境：TDX 服务器 {escape(str(env.get('tdx_server') or '-'))}；stockstats {'可用' if env.get('stockstats') else '不可用'}；pandas {escape(str(env.get('pandas') or '-'))}。</p>
      {('<ul>' + ''.join(f'<li>{escape(x)}</li>' for x in access_issues) + '</ul>') if access_issues else '<p>本次核心端点返回有效数据；个股技术指标优先使用 mootdx + stockstats，腾讯 K 线作为 fallback。</p>'}
    </section>
  </main>
</body>
</html>"""
    return html


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    def clean(value: Any) -> str:
        text = re.sub(r"<[^>]+>", "", str(value))
        text = text.replace("\n", " ").replace("|", "/")
        text = re.sub(r"\s+", " ", text).strip()
        return text

    out = ["| " + " | ".join(clean(x) for x in headers) + " |"]
    out.append("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        out.append("| " + " | ".join(clean(x) for x in row) + " |")
    return "\n".join(out)


def render_daily_markdown(snapshot: dict[str, Any]) -> str:
    sentiment = snapshot["sentiment"]
    breadth = snapshot["breadth"]
    industries = snapshot["industries"]
    board_intraday = snapshot.get("main_board_intraday_trends") or []
    top_industries = sorted(industries, key=lambda x: x["score"], reverse=True)[:10]
    weak_industries = sorted(industries, key=lambda x: x["change_pct"])[:8]
    indices = snapshot["indices"]
    ladder = " / ".join(f"{k}板:{v}家" for k, v in sentiment["ladder"].items()) or "-"

    core = "情绪强修复，指数分化"
    if sentiment["break_rate"] > 35:
        core = "高热度中有分歧"
    if breadth["down"] > breadth["up"] * 1.2:
        core = "指数强于个股"

    index_rows = []
    for item in indices:
        trend = item.get("intraday_trend") or {}
        latest = trend.get("latest") or {}
        index_rows.append(
            [
                item.get("name", ""),
                fmt(item.get("pct"), 2, "%"),
                latest.get("shape", "-"),
                f'{latest.get("low_time", "-")}/{latest.get("high_time", "-")}',
                f'{fmt(latest.get("morning_pct"), 2, "%")}/{fmt(latest.get("afternoon_pct"), 2, "%")}',
                fmt(num(latest.get("close_pos")) * 100, 0, "%") if latest else "-",
                trend.get("label", "-"),
                fmt(trend.get("three_day_pct"), 2, "%"),
                trend.get("close_path", "-"),
            ]
        )

    industry_rows = [
        [i + 1, x["name"], fmt(x["change_pct"], 2, "%"), money_yi(x["amount"]), x["zt_count"], f'{x["up_count"]}/{x["down_count"]}', x["leader"]]
        for i, x in enumerate(top_industries)
    ]
    weak_rows = [
        [i + 1, x["name"], fmt(x["change_pct"], 2, "%"), money_yi(x["amount"]), f'{x["up_count"]}/{x["down_count"]}', x["leader"]]
        for i, x in enumerate(weak_industries)
    ]
    board_rows = render_board_intraday_rows(board_intraday)
    emotion_rows = render_emotion_history_rows(snapshot["weekly"]["limit_counts"], snapshot.get("market_breadth_history") or [])
    capacity_rows = render_stock_rows(snapshot["review_stocks"]["capacity"])
    abnormal_rows = render_stock_rows(snapshot["review_stocks"]["abnormal"])

    trend_sections = []
    for pair in snapshot["review_stocks"]["trend_pairs"][:3]:
        s = pair["success"]
        tech = s.get("technical") or {}
        fails = pair.get("failures") or []
        trend_sections.extend(
            [
                f"\n### {s.get('name', '')}（{s.get('code', '')}）\n",
                f"启动观察：今日进入涨停池，{s.get('zt_stat', '-')}，首次封板 {s.get('first_seal', '-')}，封单 {money_yi(s.get('seal_fund'))}；题材/行业为 {s.get('reason') or s.get('industry') or '-'}。\n",
                f"量价验证：近 5 日涨跌幅 {fmt(tech.get('five_day_pct'), 2, '%')}，收盘位于 {'MA5 上方' if tech.get('above_ma5') else 'MA5 下方'}，日内炸板 {s.get('break_times', 0)} 次；技术源为 {tech.get('source', '-')}。\n",
                "#### 逐日回溯\n",
                md_table(["日期", "涨跌", "收盘", "振幅", "收盘位置", "成交额", "回溯标记"], stock_traceback_rows(s)),
                "\n#### 同板块失败票对比\n",
                md_table(
                    ["股票", "样本", "行业/题材", "当日涨跌", "炸板", "振幅", "3日/5日", "MA5", "日内承接", "差异提示"],
                    stock_failure_compare_rows(s, fails),
                ),
                "\n明日验证：继续封板或强于板块说明趋势延续；若跌破今日最低/回落到 MA5 下方，短线启动失败概率上升。\n",
            ]
        )

    parts = [
        f"# {TRADE_DATE} A股日度复盘\n",
        "昨日观察点校准：首次测试，无可校准项。\n",
        f"核心结论：**{core}**\n",
        "## 市场情绪\n",
        f"涨停 {sentiment['zt_count']} 家，炸板 {sentiment['zb_count']} 家，炸板率 {fmt(sentiment['break_rate'], 1, '%')}，跌停 {sentiment['dt_count']} 家，最高 {sentiment['max_height']} 连板。连板梯队：{ladder}。\n",
        f"上涨 {breadth['up']} 家，下跌 {breadth['down']} 家，涨幅 >5% {breadth['big_up']} 家，跌幅 <-5% {breadth['big_down']} 家，全 A 成交额 {money_yi(breadth['amount_yuan'])}。\n",
        "### 连续 5 日情绪变化\n",
        md_table(["日期", "东财涨停池", "炸板", "炸板率", "搜狐涨停", "涨停变化", "上涨家数", "上涨变化", "下跌家数", "成交额"], emotion_rows),
        "\n## 重点指数日内分时与 3 日小趋势\n",
        md_table(["指数", "当日分时涨跌", "日内结构", "低/高点时间", "午前/午后", "收盘位置", "3日趋势", "3日涨跌", "3日收盘路径"], index_rows),
        "\n## 板块强度\n",
        md_table(["排名", "板块", "涨跌幅", "成交额", "涨停数", "涨/跌家数", "领涨"], industry_rows),
        "\n### 弱势方向\n",
        md_table(["排名", "板块", "涨跌幅", "成交额", "涨/跌家数", "领涨"], weak_rows),
        "\n## 主线行业/题材日内分时与 3 日小趋势\n",
        md_table(["类型", "板块", "当日涨跌", "成交额", "涨停数", "日内结构", "低/高点时间", "午前/午后", "3日趋势", "3日涨跌", "3日收盘路径", "领涨"], board_rows),
        "\n## 个股样本\n",
        "### 主线容量票\n",
        md_table(["股票", "涨跌幅", "成交额", "换手", "5日", "K线", "入选原因"], capacity_rows),
        "\n### 异动观察票\n",
        md_table(["股票", "涨跌幅", "成交额", "换手", "5日", "K线", "题材/原因"], abnormal_rows),
        "\n## 强趋势股启动回溯\n",
        "\n".join(trend_sections),
        "\n## 明日观察\n",
        "1. 情绪：若涨停维持在 100 家以上且炸板率低于 25%，说明修复继续；若炸板率升至 35% 以上，说明分歧扩大。\n",
        "2. 宽度：若上涨家数继续扩张且跌幅 <-5% 个股下降，说明赚钱效应扩散；反之说明局部抱团。\n",
        "3. 指数：重点看 A股平均股价能否继续高位收盘，它比权重指数更能反映全 A 等权赚钱效应。\n",
        "4. 板块：观察主线行业/题材的 3 日路径是否延续上行，若日内再次冲高回落，说明轮动加速。\n",
    ]
    return "\n".join(parts)


def render_weekly_report(snapshot: dict[str, Any]) -> str:
    indices = snapshot["indices"]
    klines = snapshot["index_klines"]
    weekly_counts = snapshot["weekly"]["limit_counts"]
    dates = snapshot["weekly"]["dates"]
    industries = snapshot["industries"]
    top_industries = sorted(industries, key=lambda x: x["score"], reverse=True)[:8]

    index_rows = []
    for item in indices:
        symbol = item["symbol"]
        series = klines.get(symbol, [])
        week_pct = None
        if len(series) >= 5 and series[-5]["close"]:
            week_pct = (series[-1]["close"] / series[-5]["close"] - 1) * 100
        tech = item.get("technical") or {}
        index_rows.append(
            [
                escape(item["name"]),
                fmt(week_pct, 2, "%"),
                fmt(item["pct"], 2, "%"),
                fmt(tech.get("five_day_pct"), 2, "%"),
                "MA20上方" if tech.get("above_ma20") else "MA20下方",
            ]
        )

    count_rows = [
        [
            x["date"],
            str(x["zt_count"]),
            str(x["zb_count"]),
            fmt(x["break_rate"], 1, "%"),
            str(x["dt_count"]),
            str(x["max_height"]),
        ]
        for x in weekly_counts
    ]
    avg_break = sum(x["break_rate"] for x in weekly_counts) / len(weekly_counts) if weekly_counts else 0
    avg_zt = sum(x["zt_count"] for x in weekly_counts) / len(weekly_counts) if weekly_counts else 0

    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{dates[0] if dates else TRADE_DATE} 至 {dates[-1] if dates else TRADE_DATE} A股周度复盘测试</title>
  <link rel="stylesheet" href="../designs/a-stock-data-guide/report.css">
</head>
<body>
  <main class="page">
    <header class="hero">
      <div>
        <p class="eyebrow">a-stock-data × 盘后复盘 Skill · 测试报告</p>
        <h1>A股周度复盘</h1>
        <p>区间：{escape(dates[0] if dates else TRADE_DATE)} 至 {escape(dates[-1] if dates else TRADE_DATE)}</p>
      </div>
      <div class="hero-metric"><span>周度结论</span><strong>情绪高位，轮动加快</strong></div>
    </header>

    <section class="metric-grid">
      <div><span>日均涨停</span><strong>{fmt(avg_zt, 1)}</strong></div>
      <div><span>均炸板率</span><strong>{fmt(avg_break, 1, "%")}</strong></div>
      <div><span>本周最后交易日涨停</span><strong>{snapshot["sentiment"]["zt_count"]}</strong></div>
      <div><span>本周最后交易日最高板</span><strong>{snapshot["sentiment"]["max_height"]}</strong></div>
    </section>

    <section>
      <h2>一、指数周度结构</h2>
      {table(["指数", "区间涨跌", "最后交易日", "近5日", "均线位置"], index_rows)}
      <p class="note">区间涨跌来自腾讯指数日 K；个股样本技术指标在日度报告中优先使用 mootdx + stockstats。</p>
    </section>

    <section>
      <h2>二、情绪温度</h2>
      {table(["日期", "涨停", "炸板", "炸板率", "跌停", "最高连板"], count_rows)}
      <p>周内情绪的关键不是涨停绝对数量，而是炸板率是否同步抬升。若涨停高但炸板率也高，说明追高资金承接开始变差。</p>
    </section>

    <section>
      <h2>三、主线与轮动</h2>
      {table(["排名", "板块", "最后交易日涨跌", "成交额", "涨停数", "涨/跌家数", "领涨"], [[str(i+1), escape(x["name"]), fmt(x["change_pct"],2,"%"), money_yi(x["amount"]), str(x["zt_count"]), f'{x["up_count"]}/{x["down_count"]}', escape(x["leader"])] for i, x in enumerate(top_industries)])}
      <p class="note">本周板块表使用最后交易日横截面，不等同于整周涨幅排名；适合判断周末复盘的资金落点。</p>
    </section>

    <section>
      <h2>四、下周观察</h2>
      <ol>
        <li>若日均涨停维持在 100 家以上且炸板率回落，情绪仍在扩散；若炸板率继续上行，优先按分歧处理。</li>
        <li>观察强势板块的领涨股是否继续高开承接，若领涨股低开低走，板块容易从主线退为轮动。</li>
        <li>指数层面看上证和创业板是否同向，若指数继续分化，容量票与小票的赚钱效应可能割裂。</li>
      </ol>
    </section>
  </main>
</body>
</html>"""
    return html


def render_guide() -> str:
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>a-stock-data 通俗使用说明</title>
  <link rel="stylesheet" href="report.css">
</head>
<body>
  <main class="page guide">
    <header class="hero">
      <div>
        <p class="eyebrow">仓库学习笔记 · simonlin1212/a-stock-data</p>
        <h1>a-stock-data 怎么用</h1>
        <p>它不是一个传统 Python 包，而是一个“数据 Skill”：Markdown 里写清楚每个数据源、每个端点和可直接复制执行的 Python 函数。</p>
      </div>
      <div class="hero-metric"><span>核心理解</span><strong>公共 helper 串 40 个端点</strong></div>
    </header>

    <section>
      <h2>一、你可以怎么用</h2>
      <div class="cards">
        <article><h3>给 AI 助手当上下文</h3><p>把 <code>SKILL.md</code> 放进 Claude/Codex 的 skill 或项目上下文里，然后直接问“查 688017 估值”“今天涨停情绪怎样”。</p></article>
        <article><h3>复制函数到脚本里跑</h3><p>需要哪个能力就复制对应代码块。东财接口先复制 <code>em_get()</code>，mootdx 先复制 <code>tdx_client()</code>。</p></article>
        <article><h3>做投研流水线</h3><p>把行情、资金、涨跌停、研报、公告、互动易拼成自己的报告脚本。本次日/周复盘就是这种用法。</p></article>
      </div>
    </section>

    <section>
      <h2>二、底层怎么串数据</h2>
      <div class="flow">
        <div>用户问题<br><small>复盘 / 估值 / 题材</small></div>
        <span>→</span>
        <div>公共 helper<br><small>em_get / tdx_client / get_prefix</small></div>
        <span>→</span>
        <div>十层数据源<br><small>行情、研报、信号、资金、公告、打板、期权、热榜</small></div>
        <span>→</span>
        <div>结构化聚合<br><small>表格、评分、风险、观察点</small></div>
      </div>
      <p>关键原则：行情/K 线优先 mootdx 和腾讯；东财只拿它独有的数据，并且所有东财请求必须走 <code>em_get()</code> 串行限流。</p>
    </section>

    <section>
      <h2>三、复盘报告的串联方式</h2>
      <table>
        <thead><tr><th>复盘模块</th><th>使用端点</th><th>产出</th></tr></thead>
        <tbody>
          <tr><td>市场整体</td><td>腾讯指数行情 + 腾讯日 K</td><td>涨跌幅、成交额、MA/RSI/MACD、收盘位置</td></tr>
          <tr><td>市场情绪</td><td>东财涨停/炸板/跌停/昨涨停池</td><td>涨停数、炸板率、连板高度、晋级率</td></tr>
          <tr><td>板块强度</td><td>东财行业 clist + 涨停池行业字段</td><td>板块涨跌、涨停数、领涨股、强度评分</td></tr>
          <tr><td>个股观察</td><td>全 A clist + 涨停揭秘 + 腾讯日 K</td><td>容量票、异动票、5日趋势、题材原因</td></tr>
          <tr><td>风险/观察</td><td>以上指标交叉验证</td><td>只写可验证条件，不写主观喊单</td></tr>
        </tbody>
      </table>
    </section>

    <section>
      <h2>四、排查 bug 的顺序</h2>
      <ol>
        <li>先看是哪一层失败：mootdx、腾讯、东财、同花顺、百度、巨潮、iwencai 不要混在一起排。</li>
        <li>东财空数据先降频：串行、间隔大于 1 秒、带 UA/Referer。403/429 通常是风控，不要并发重试。</li>
        <li>腾讯乱码先查编码：必须 GBK；字段索引也要按仓库里的速查表，不要把 43 当 PB。</li>
        <li>mootdx 分钟线先查参数：必须是 <code>frequency</code>，不是 <code>category</code>；跨除权要自己处理复权。</li>
        <li>巨潮公告查不到先查 orgId：不能硬拼 <code>gssx0{code}</code>，要走映射表。</li>
        <li>iwencai 401 只查两件事：API Key 和 X-Claw 头。</li>
      </ol>
    </section>

    <section>
      <h2>五、本次测试的限制</h2>
      <p>当前环境已安装 <code>mootdx</code> 和 <code>stockstats</code>。个股技术指标优先使用通达信 K 线和 stockstats；指数与板块分时使用东财 <code>trends2</code>；若某层数据失败，报告会在数据访问问题中标注。</p>
    </section>
  </main>
</body>
</html>"""


def render_css() -> str:
    return """
:root {
  --bg: #f5f7f4;
  --paper: #ffffff;
  --ink: #1f2933;
  --muted: #68717d;
  --line: #dfe5df;
  --accent: #176b5d;
  --accent-2: #8d4e19;
  --up: #bd2d2d;
  --down: #16734b;
  --flat: #667085;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: -apple-system, "SF Pro Text", "PingFang SC", "Noto Sans SC", sans-serif;
  line-height: 1.72;
}
.page {
  width: min(1180px, calc(100vw - 40px));
  margin: 0 auto;
  padding: 32px 0 72px;
}
.hero {
  display: grid;
  grid-template-columns: 1fr minmax(240px, 320px);
  gap: 24px;
  align-items: stretch;
  padding: 30px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 8px;
}
.eyebrow {
  margin: 0 0 8px;
  color: var(--accent);
  font-size: 14px;
  font-weight: 700;
}
h1, h2, h3, h4, h5 { line-height: 1.25; margin: 0; }
h1 { font-size: clamp(32px, 4vw, 54px); letter-spacing: 0; }
h2 { font-size: 24px; margin-bottom: 16px; }
h3 { font-size: 18px; margin: 20px 0 10px; }
h4 { font-size: 17px; margin-bottom: 8px; }
h5 { font-size: 15px; margin: 16px 0 8px; }
p { margin: 10px 0 0; }
small, .note { color: var(--muted); }
.hero-metric {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 8px;
  padding: 20px;
  background: #eef4ef;
  border: 1px solid #d7e4db;
  border-radius: 8px;
}
.hero-metric span { color: var(--muted); }
.hero-metric strong { font-size: 30px; color: var(--accent); }
section {
  margin-top: 24px;
  padding: 26px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 8px;
}
.metric-grid {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
  padding: 0;
  background: transparent;
  border: 0;
}
.metric-grid div {
  min-height: 96px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
  padding: 18px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 8px;
}
.metric-grid span { color: var(--muted); font-size: 13px; }
.metric-grid strong { font-size: 25px; }
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}
th, td {
  padding: 10px 11px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}
th {
  color: #384252;
  background: #f7f8f5;
  font-weight: 700;
}
.up { color: var(--up); font-weight: 700; }
.down { color: var(--down); font-weight: 700; }
.flat { color: var(--flat); }
.cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}
.cards article {
  padding: 18px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fbfcf9;
}
.flow {
  display: grid;
  grid-template-columns: 1fr auto 1fr auto 1fr auto 1fr;
  gap: 12px;
  align-items: center;
}
.flow div {
  min-height: 92px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fbfcf9;
  font-weight: 700;
}
.flow span {
  color: var(--accent-2);
  font-weight: 800;
}
.trend-card {
  margin-top: 14px;
  padding: 18px;
  background: #fbfcf9;
}
.verify {
  color: var(--accent-2);
  font-weight: 700;
}
code {
  padding: 2px 6px;
  border-radius: 5px;
  background: #eef1ee;
}
ul, ol { margin: 10px 0 0; padding-left: 22px; }
@media (max-width: 900px) {
  .page { width: min(100vw - 24px, 1180px); padding-top: 12px; }
  .hero { grid-template-columns: 1fr; padding: 22px; }
  .metric-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .cards { grid-template-columns: 1fr; }
  .flow { grid-template-columns: 1fr; }
  .flow span { display: none; }
  section { padding: 18px; overflow-x: auto; }
}
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate A-share daily and weekly review reports.")
    parser.add_argument("--trade-date", default=TRADE_DATE, help="Trade date in YYYY-MM-DD format.")
    parser.add_argument("--output-root", default=str(ROOT), help="Repository/output root directory.")
    return parser.parse_args()


def main() -> None:
    global ROOT, REPORT_DIR, GUIDE_DIR, SNAPSHOT_DIR, TRADE_DATE, TRADE_DATE_COMPACT

    args = parse_args()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.trade_date):
        raise ValueError("--trade-date must be YYYY-MM-DD")

    ROOT = Path(args.output_root).resolve()
    REPORT_DIR = ROOT / "reports"
    GUIDE_DIR = ROOT / "designs" / "a-stock-data-guide"
    SNAPSHOT_DIR = ROOT / "data" / "snapshots"
    TRADE_DATE = args.trade_date
    TRADE_DATE_COMPACT = TRADE_DATE.replace("-", "")

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    GUIDE_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

    snapshot = collect_snapshot()
    (SNAPSHOT_DIR / f"a_stock_review_{TRADE_DATE_COMPACT}.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (GUIDE_DIR / "report.css").write_text(render_css(), encoding="utf-8")
    (GUIDE_DIR / "index.html").write_text(render_guide(), encoding="utf-8")
    (REPORT_DIR / f"daily-review-{TRADE_DATE_COMPACT}.html").write_text(render_daily_report(snapshot), encoding="utf-8")
    (REPORT_DIR / f"daily-review-{TRADE_DATE_COMPACT}.md").write_text(render_daily_markdown(snapshot), encoding="utf-8")
    (REPORT_DIR / f"weekly-review-{TRADE_DATE_COMPACT}.html").write_text(render_weekly_report(snapshot), encoding="utf-8")

    print("generated:")
    print(GUIDE_DIR / "index.html")
    print(REPORT_DIR / f"daily-review-{TRADE_DATE_COMPACT}.html")
    print(REPORT_DIR / f"daily-review-{TRADE_DATE_COMPACT}.md")
    print(REPORT_DIR / f"weekly-review-{TRADE_DATE_COMPACT}.html")
    if snapshot["access_issues"]:
        print("access issues:")
        for issue in snapshot["access_issues"]:
            print("-", issue)


if __name__ == "__main__":
    main()
