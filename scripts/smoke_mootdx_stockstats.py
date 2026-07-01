from __future__ import annotations

import socket

from mootdx.quotes import Quotes
from stockstats import StockDataFrame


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


def probe(ip: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def tdx_client():
    for server in TDX_SERVERS:
        if probe(*server):
            return Quotes.factory(market="std", server=server), server
    raise RuntimeError("所有内置 TDX TCP 服务器不可达，请检查网络或更新 TDX_SERVERS。")


def main() -> None:
    client, server = tdx_client()
    bars = client.bars(symbol="600519", frequency=9, offset=30)
    if bars.empty:
        raise RuntimeError("mootdx 返回空 K 线。")

    stock = StockDataFrame.retype(bars.rename(columns={"vol": "volume"}).copy())
    view = stock[["close", "macd", "rsi_14"]].tail(3)

    print(f"mootdx OK, server={server[0]}:{server[1]}, bars={len(bars)}")
    print("stockstats OK")
    print(view.to_string())


if __name__ == "__main__":
    main()
