"""
scanner.py  -  Phase 2 of the memecoin scanner
==============================================

Runs 24/7 on your server. It:
  1. Listens for pump.fun "graduations" (a coin filling its bonding curve and
     moving to a real DEX) via PumpPortal's free live feed.
  2. Waits a few minutes, then rug-checks each one with rug_check.py.
  3. Scores its momentum (buy pressure, volume, price direction).
  4. Sends a Telegram alert for coins that pass both filters, and opens a
     pretend $100 paper trade on each (take-profit / stop-loss / time limit).
  5. Logs every coin it checked to checked.csv (used for paper trading later).

Commands:
    python scanner.py                 # run the scanner
    python scanner.py --find-chat-id  # one-off: find your Telegram chat id
    python scanner.py --test-alert    # one-off: send yourself a test message
    python scanner.py --paper-report  # how the pretend trades have done

Settings live in the .env file next to this script (see README). Nothing here
can buy, sell or touch a wallet. Just for fun, not financial advice.
"""

import asyncio
import csv
import html
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# Settings (from .env, with sensible defaults)
# ---------------------------------------------------------------------------

def load_env(path=os.path.join(HERE, ".env")):
    """Read KEY=value lines from .env into the environment."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
import rug_check as rc  # noqa: E402  (imported after .env so it sees SOLANA_RPC_URL)


def setting(name, default, cast=str):
    value = os.environ.get(name)
    return cast(value) if value not in (None, "") else default


BOT_TOKEN = setting("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = setting("TELEGRAM_CHAT_ID", "")
CHECKER_URL = setting("CHECKER_URL", "https://rabol1.github.io/rug-check/")
PUMPPORTAL_KEY = setting("PUMPPORTAL_API_KEY", "")

MAX_RUG_SCORE = setting("MAX_RUG_SCORE", 30, int)          # alert only if rug score <= this
MIN_MOMENTUM = setting("MIN_MOMENTUM", 50, int)            # ...and momentum >= this
MIN_LIQUIDITY_USD = setting("MIN_LIQUIDITY_USD", 15000, float)
CHECK_DELAYS = [int(x) for x in setting("CHECK_DELAYS_SECONDS", "180,900").split(",")]
SUMMARY_EVERY_HOURS = setting("SUMMARY_EVERY_HOURS", 24, float)

# Paper trading: a pretend $100 on every alert, sold at take-profit, stop-loss or time limit
PAPER_TP = setting("PAPER_TAKE_PROFIT_PCT", 100, float)
PAPER_SL = setting("PAPER_STOP_LOSS_PCT", 50, float)
PAPER_MAX_HOLD_MIN = setting("PAPER_MAX_HOLD_MINUTES", 60, float)
PAPER_POLL_SECONDS = setting("PAPER_POLL_SECONDS", 20, float)
PAPER_COST_PCT = setting("PAPER_COST_PCT", 2, float)   # rough fees + slippage for a buy and a sell
PAPER_STAKE = 100
# Extra take-profit/stop-loss pairs tested silently on the same price moves
SHADOW_STRATEGIES = setting("PAPER_SHADOW_STRATEGIES", "25/15,50/25,50/50,200/50,300/75")

FEED_URL = "wss://pumpportal.fun/api/data" + (f"?api-key={PUMPPORTAL_KEY}" if PUMPPORTAL_KEY else "")
LOG_FILE = os.path.join(HERE, "checked.csv")
PAPER_FILE = os.path.join(HERE, "paper_trades.csv")


def log(msg):
    print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} {msg}", flush=True)


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

def telegram(method, **params):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    response = requests.post(url, json=params, timeout=15)
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram said: {data.get('description')}")
    return data["result"]


def send(text):
    if not (BOT_TOKEN and CHAT_ID):
        log("Telegram not set up yet; would have sent:\n" + text)
        return
    try:
        telegram("sendMessage", chat_id=CHAT_ID, text=text, parse_mode="HTML",
                 disable_web_page_preview=True)
    except Exception as error:  # never let a Telegram hiccup stop the scanner
        log(f"Telegram send failed: {error}")


def find_chat_id():
    if not BOT_TOKEN:
        print("Add TELEGRAM_BOT_TOKEN to .env first.")
        return None
    updates = telegram("getUpdates")
    chats = {u["message"]["chat"]["id"] for u in updates if "message" in u}
    if not chats:
        print("No messages found. Open your bot in Telegram, press Start (or send it 'hi'), then try again.")
        return None
    chat_id = sorted(chats)[-1]
    print(f"Your chat id is: {chat_id}")
    return chat_id


# ---------------------------------------------------------------------------
# Momentum: is there real buying happening right now?
# ---------------------------------------------------------------------------

def momentum(pair):
    """Score 0-100 from the last 5 minutes / hour of trading, with reasons."""
    if not pair:
        return 0, ["no market data yet"]
    txns = pair.get("txns") or {}
    m5 = txns.get("m5") or {}
    buys, sells = m5.get("buys", 0), m5.get("sells", 0)
    liquidity = (pair.get("liquidity") or {}).get("usd") or 0
    vol5 = (pair.get("volume") or {}).get("m5") or 0
    change = pair.get("priceChange") or {}
    ch5, ch1h = change.get("m5") or 0, change.get("h1") or 0

    score, why = 0, []
    ratio = buys / max(sells, 1)
    if ratio >= 2:
        score += 30
    elif ratio >= 1.5:
        score += 20
    elif ratio >= 1.2:
        score += 10
    why.append(f"5m: {buys} buys / {sells} sells")

    turnover = vol5 / liquidity if liquidity else 0
    if turnover >= 0.5:
        score += 25
    elif turnover >= 0.2:
        score += 15
    elif turnover >= 0.1:
        score += 5
    why.append(f"5m volume ${vol5:,.0f}")

    if ch5 > 10:
        score += 20
    elif ch5 > 0:
        score += 10
    if ch1h > 0:
        score += 10
    why.append(f"price 5m {ch5:+.0f}%, 1h {ch1h:+.0f}%")

    trades = buys + sells
    if trades >= 100:
        score += 15
    elif trades >= 40:
        score += 8
    return min(score, 100), why


# ---------------------------------------------------------------------------
# Checking one coin
# ---------------------------------------------------------------------------

def evaluate(mint):
    """Rug-check + momentum. Blocking (network calls), so run it in a thread."""
    data = rc.fetch_all(mint)
    data["mint"] = mint
    report = rc.analyse(data)
    pair = rc.best_pair(data["dex"], mint)
    mom, mom_why = momentum(pair)
    return report, pair, mom, mom_why


def passes(report, pair, mom):
    liquidity = ((pair or {}).get("liquidity") or {}).get("usd") or 0
    return report.score <= MAX_RUG_SCORE and mom >= MIN_MOMENTUM and liquidity >= MIN_LIQUIDITY_USD


def format_alert(mint, name, symbol, report, pair, mom, mom_why):
    liq = (pair.get("liquidity") or {}).get("usd") or 0
    mcap = pair.get("marketCap") or pair.get("fdv") or 0
    flags = [m for level, _, m in report.findings if level in ("CRITICAL", "WARNING")][:3]
    lines = [
        f"🚀 <b>{html.escape(name or '?')} (${html.escape(symbol or '?')})</b> graduated",
        f"Rug risk: <b>{report.score}/100</b>  ·  Momentum: <b>{mom}/100</b>",
        f"Mcap ${mcap:,.0f}  ·  Liquidity ${liq:,.0f}",
        "· " + html.escape(" · ".join(mom_why)),
    ]
    if flags:
        lines.append("⚠️ " + html.escape(" | ".join(flags)))
    lines += [
        "",
        f'<a href="{CHECKER_URL}?t={mint}">Full rug check</a>  ·  <a href="{html.escape(pair.get("url") or "")}">Chart</a>',
        f"<code>{mint}</code>",
        "<i>Paper-trade first. Max $100 a trade.</i>",
    ]
    return "\n".join(lines)


def log_row(mint, symbol, stage, report, pair, mom, alerted):
    new = not os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_utc", "mint", "symbol", "check_after_s", "rug_score", "momentum",
                        "price_usd", "liquidity_usd", "mcap_usd", "alerted"])
        p = pair or {}
        w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), mint, symbol, stage,
                    report.score if report else "", mom, p.get("priceUsd", ""),
                    (p.get("liquidity") or {}).get("usd", ""), p.get("marketCap") or p.get("fdv") or "",
                    int(alerted)])


# ---------------------------------------------------------------------------
# Paper trading: pretend money only. Nothing is ever bought or sold.
# ---------------------------------------------------------------------------

def strategies():
    """[(name, take_profit_pct, stop_loss_pct)], your main one first."""
    out = [("main", PAPER_TP, PAPER_SL)]
    for item in SHADOW_STRATEGIES.split(","):
        if "/" in item:
            tp, sl = item.strip().split("/")
            name = f"+{float(tp):g}/-{float(sl):g}"
            if (float(tp), float(sl)) != (PAPER_TP, PAPER_SL):
                out.append((name, float(tp), float(sl)))
    return out


def price_now(mint):
    """(price, liquidity) right now, or None if DexScreener didn't answer."""
    try:
        r = requests.get(rc.DEXSCREENER_URL.format(mint=mint), timeout=10)
        if r.status_code != 200:
            return None
        pair = rc.best_pair(r.json(), mint)
    except (requests.RequestException, ValueError):
        return None
    if not pair:
        return (0.0, 0.0)
    return (float(pair.get("priceUsd") or 0), ((pair.get("liquidity") or {}).get("usd") or 0))


def paper_log(row):
    new = not os.path.exists(PAPER_FILE)
    with open(PAPER_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["closed_utc", "mint", "symbol", "strategy", "entry_price", "exit_price",
                        "reason", "minutes_held", "peak_pct", "pnl_pct_after_costs"])
        w.writerow(row)


def paper_totals(strategy="main"):
    """(trades, wins, total $ profit) for one strategy, from the log."""
    if not os.path.exists(PAPER_FILE):
        return 0, 0, 0.0
    with open(PAPER_FILE) as f:
        rows = [r for r in csv.DictReader(f) if r["strategy"] == strategy]
    pnl = [float(r["pnl_pct_after_costs"]) for r in rows]
    return len(rows), sum(1 for x in pnl if x > 0), sum(PAPER_STAKE * x / 100 for x in pnl)


class PaperTrade:
    def __init__(self, mint, symbol, entry_price):
        self.mint, self.symbol, self.entry = mint, symbol or mint[:6], entry_price
        self.start = time.time()
        self.peak = 0.0
        self.open = {name: (tp, sl) for name, tp, sl in strategies()}

    def close(self, name, change_pct, exit_price, reason):
        self.open.pop(name, None)
        held = (time.time() - self.start) / 60
        pnl = max(change_pct - PAPER_COST_PCT, -100)
        paper_log([datetime.now(timezone.utc).isoformat(timespec="seconds"), self.mint, self.symbol, name,
                   self.entry, exit_price, reason, round(held, 1), round(self.peak, 1), round(pnl, 1)])
        if name == "main":
            n, wins, total = paper_totals()
            emoji = "🟢" if pnl > 0 else "🔴"
            log(f"  Paper trade {self.symbol}: {reason} {pnl:+.0f}%")
            send(f"{emoji} <b>Paper trade closed: {html.escape(self.symbol)}</b>\n"
                 f"{html.escape(reason)} after {held:.0f} min: <b>{pnl:+.0f}%</b> "
                 f"(${PAPER_STAKE} → ${PAPER_STAKE * (1 + pnl / 100):,.0f})\n"
                 f"Peak while held: {self.peak:+.0f}%\n"
                 f"Running total: {n} trades, {wins} wins, <b>{'+' if total >= 0 else '-'}${abs(total):,.0f}</b>\n"
                 f"<i>Pretend money. Includes ~{PAPER_COST_PCT:g}% est. costs.</i>")

    async def run(self):
        if self.entry <= 0:
            return
        log(f"  Paper buy {self.symbol} at ${self.entry:.10g}")
        missing = 0
        while self.open:
            await asyncio.sleep(PAPER_POLL_SECONDS)
            quote = await asyncio.to_thread(price_now, self.mint)
            if quote is None:
                continue  # DexScreener hiccup: just try again next time
            price, liquidity = quote
            if price <= 0 or liquidity < 1000:
                missing += 1
                if missing >= 3:  # market gone for a minute: treat as rugged
                    for name in list(self.open):
                        self.close(name, -100, 0, "Rugged / no market")
                continue
            missing = 0
            change = (price / self.entry - 1) * 100
            self.peak = max(self.peak, change)
            for name, (tp, sl) in list(self.open.items()):
                if change >= tp:
                    self.close(name, change, price, f"Take-profit +{tp:g}%")
                elif change <= -sl:
                    self.close(name, change, price, f"Stop-loss -{sl:g}%")
            if self.open and time.time() - self.start >= PAPER_MAX_HOLD_MIN * 60:
                for name in list(self.open):
                    self.close(name, change, price, f"Time limit {PAPER_MAX_HOLD_MIN:g} min")


def paper_report():
    if not os.path.exists(PAPER_FILE):
        print("No paper trades closed yet.")
        return
    print(f"{'STRATEGY':<11}{'TRADES':>7}{'WINS':>6}{'P/L $':>9}")
    for name, tp, sl in strategies():
        n, wins, total = paper_totals(name)
        label = "YOURS" if name == "main" else name
        print(f"{label:<11}{n:>7}{wins:>6}{total:>+9,.0f}")
    print(f"YOURS = +{PAPER_TP:g}% / -{PAPER_SL:g}%. ${PAPER_STAKE} per trade, ~{PAPER_COST_PCT:g}% costs.")


# ---------------------------------------------------------------------------
# The main loop
# ---------------------------------------------------------------------------

class Scanner:
    def __init__(self):
        self.alerted = set()
        self.queued = set()
        self.stats = {"graduations": 0, "checked": 0, "alerts": 0, "errors": 0}
        self.last_summary = time.time()

    async def handle(self, msg):
        """Called for every message from the live feed."""
        mint = msg.get("mint")
        if not mint or not rc.is_valid_address(mint):
            return  # subscription confirmations etc.
        tx = (msg.get("txType") or "").lower()
        if tx and tx not in ("migrate", "migration"):
            return
        if mint in self.queued:
            return
        self.queued.add(mint)
        self.stats["graduations"] += 1
        log(f"Graduated: {msg.get('symbol') or ''} {mint}")
        asyncio.create_task(self.follow(mint, msg.get("name"), msg.get("symbol")))

    async def follow(self, mint, name, symbol):
        """Check a coin at each delay; alert the first time it passes."""
        waited = 0
        for delay in CHECK_DELAYS:
            await asyncio.sleep(delay - waited)
            waited = delay
            try:
                report, pair, mom, mom_why = await asyncio.to_thread(evaluate, mint)
            except Exception as error:
                self.stats["errors"] += 1
                log(f"Check failed for {mint}: {error}")
                continue
            self.stats["checked"] += 1
            if pair and not symbol:
                base = pair.get("baseToken") or {}
                name, symbol = base.get("name"), base.get("symbol")
            ok = passes(report, pair, mom) and mint not in self.alerted
            log_row(mint, symbol, delay, report, pair, mom, ok)
            log(f"  {symbol or mint[:6]} after {delay}s: rug {report.score}, momentum {mom}{' -> ALERT' if ok else ''}")
            if ok:
                self.alerted.add(mint)
                self.stats["alerts"] += 1
                send(format_alert(mint, name, symbol, report, pair, mom, mom_why))
                entry = float(pair.get("priceUsd") or 0)
                asyncio.create_task(PaperTrade(mint, symbol, entry).run())
                return
            if report.score >= 75:
                return  # clearly a scam: don't waste another check
        self.queued.discard(mint)

    def maybe_summary(self):
        if time.time() - self.last_summary >= SUMMARY_EVERY_HOURS * 3600:
            s = self.stats
            send(f"📊 Still running. Last {SUMMARY_EVERY_HOURS:g}h: {s['graduations']} graduations, "
                 f"{s['checked']} checks, {s['alerts']} alerts, {s['errors']} errors.")
            self.stats = {k: 0 for k in s}
            self.last_summary = time.time()

    async def run(self):
        import websockets
        send("✅ Scanner started. Watching pump.fun graduations.")
        backoff = 5
        while True:
            try:
                async with websockets.connect(FEED_URL, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    log("Connected to PumpPortal, listening for graduations")
                    backoff = 5
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(msg, dict):
                            await self.handle(msg)
                        self.maybe_summary()
            except Exception as error:
                log(f"Feed disconnected ({error}); reconnecting in {backoff}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300)  # one connection only, back off politely


def main():
    if "--find-chat-id" in sys.argv:
        find_chat_id()
    elif "--paper-report" in sys.argv:
        paper_report()
    elif "--test-alert" in sys.argv:
        send("👋 Test alert from your memecoin scanner. If you can read this, alerts work.")
        print("Sent (check Telegram)." if BOT_TOKEN and CHAT_ID else "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env first.")
    else:
        log(f"Filters: rug <= {MAX_RUG_SCORE}, momentum >= {MIN_MOMENTUM}, liquidity >= ${MIN_LIQUIDITY_USD:,.0f}, checks at {CHECK_DELAYS}s")
        asyncio.run(Scanner().run())


if __name__ == "__main__":
    main()
