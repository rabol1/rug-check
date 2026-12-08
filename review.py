"""
review.py - how did the alerts actually do?

Reads checked.csv, looks up each alerted coin's price now, and shows what
$100 in each would be worth today. Read-only: buys nothing.

    python review.py
"""

import csv
import os
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rug_check as rc  # noqa: E402

STAKE = 100


def current_pair(mint):
    try:
        r = requests.get(rc.DEXSCREENER_URL.format(mint=mint), timeout=15)
        return rc.best_pair(r.json(), mint) if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def main():
    path = os.path.join(HERE, "checked.csv")
    if not os.path.exists(path):
        print("No checked.csv yet. Let the scanner run for a while first.")
        return
    with open(path) as f:
        alerts = [r for r in csv.DictReader(f) if r.get("alerted") == "1" and r.get("price_usd")]
    if not alerts:
        print("No alerts logged yet.")
        return

    print(f"{'COIN':<10}{'TIME':>7}{'CHANGE':>9}{'$100->':>8}")
    total_now = 0.0
    results = []
    for row in alerts:
        pair = current_pair(row["mint"])
        time.sleep(0.3)
        then = float(row["price_usd"])
        now = float(pair["priceUsd"]) if pair and pair.get("priceUsd") else 0.0
        liq = ((pair or {}).get("liquidity") or {}).get("usd") or 0
        if liq < 1000:
            now = 0.0  # no real market left: treat as worth nothing
        change = (now / then - 1) * 100 if then else -100
        worth = STAKE * (1 + change / 100)
        total_now += worth
        results.append(change)
        name = (row.get("symbol") or row["mint"][:6])[:9]
        when = row["time_utc"][11:16]
        print(f"{name:<10}{when:>7}{change:>+8.0f}%{worth:>7.0f}")

    spent = STAKE * len(alerts)
    wins = sum(1 for c in results if c > 0)
    big = sum(1 for c in results if c >= 100)
    dead = sum(1 for c in results if c <= -90)
    print("-" * 34)
    print(f"Alerts: {len(alerts)}   up: {wins}   doubled+: {big}   ~dead: {dead}")
    print(f"Put in ${spent:,.0f}  ->  worth ${total_now:,.0f} now  ({total_now - spent:+,.0f})")
    print("Before fees and slippage, which would make it worse.")


if __name__ == "__main__":
    main()
