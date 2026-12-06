"""
rug_check.py  -  Phase 1 of the memecoin scanner
=================================================

Give it a Solana token address and it gives you a rug-risk score from
0 (fewer red flags) to 100 (run), with a plain-English reason for every point.

    python rug_check.py <TOKEN_ADDRESS>
    python rug_check.py <TOKEN_ADDRESS> --json      # machine-readable output

IMPORTANT: a low score is NOT a "safe" or "buy" signal. It only means none of
the scam patterns this script knows about were found. This is a fun project,
not financial advice.

Data sources (all free, read-only, nothing is ever bought or signed):
  1. Solana RPC     - the token's on-chain settings and its biggest holders
  2. DexScreener    - price, liquidity, age and buy/sell activity
  3. RugCheck.xyz   - a second opinion from a dedicated scam checker
"""

import json
import os
import sys
import time

import requests

# ---------------------------------------------------------------------------
# Settings. The only one you might change is the RPC URL (see README, step 4).
# ---------------------------------------------------------------------------

# A free Helius key makes this faster and more reliable than the public RPC.
# Set it with:  export SOLANA_RPC_URL="https://mainnet.helius-rpc.com/?api-key=YOUR_KEY"
RPC_URL = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
DEXSCREENER_URL = "https://api.dexscreener.com/token-pairs/v1/solana/{mint}"
RUGCHECK_URL = "https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary"
TIMEOUT_SECONDS = 15

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


# ---------------------------------------------------------------------------
# Small helpers: decoding Solana addresses
# ---------------------------------------------------------------------------

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(text):
    """Turn a Solana address (base58 text) into its 32 raw bytes."""
    number = 0
    for char in text:
        if char not in B58_ALPHABET:
            raise ValueError(f"'{char}' is not a valid character in a Solana address")
        number = number * 58 + B58_ALPHABET.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    leading_zeros = len(text) - len(text.lstrip("1"))
    return b"\x00" * leading_zeros + raw


def is_valid_address(text):
    try:
        return len(b58decode(text)) == 32
    except ValueError:
        return False


# Ed25519 maths: normal wallets are points on the curve; addresses controlled
# by programs (liquidity pools, bonding curves, lockers) are deliberately OFF
# the curve. That's how we tell a whale's wallet from a pool's vault.
_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def is_on_curve(address):
    raw = b58decode(address)
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    sign = raw[31] >> 7
    if y >= _P:
        return False
    u = (y * y - 1) % _P
    v = (_D * y * y + 1) % _P
    x_squared = (u * pow(v, _P - 2, _P)) % _P
    if x_squared == 0:
        return sign == 0
    return pow(x_squared, (_P - 1) // 2, _P) == 1  # is it a perfect square?


# ---------------------------------------------------------------------------
# Fetching data
# ---------------------------------------------------------------------------

def rpc(method, params):
    """Call the Solana RPC, retrying a couple of times if we're rate limited."""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    for attempt in range(3):
        response = requests.post(RPC_URL, json=body, timeout=TIMEOUT_SECONDS)
        if response.status_code == 429:  # too many requests: wait and retry
            time.sleep(2 * (attempt + 1))
            continue
        response.raise_for_status()
        data = response.json()
        if "error" in data:
            raise RuntimeError(f"RPC error from {method}: {data['error'].get('message')}")
        return data["result"]
    raise RuntimeError("The Solana RPC keeps rate-limiting us. A free Helius key fixes this (README step 4).")


def get_json(url):
    """GET a URL and return its JSON, or None if the service is unavailable."""
    try:
        response = requests.get(url, timeout=TIMEOUT_SECONDS, headers={"Accept": "application/json"})
        if response.status_code != 200:
            return None
        return response.json()
    except (requests.RequestException, ValueError):
        return None


def fetch_all(mint):
    """Collect everything we need about a token into one dictionary."""
    mint_account = rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    if not mint_account or not mint_account.get("value"):
        raise RuntimeError("No account found at that address. Is it the right token address?")

    largest = rpc("getTokenLargestAccounts", [mint])["value"]
    holder_addresses = [h["address"] for h in largest]
    holder_accounts = rpc("getMultipleAccounts", [holder_addresses, {"encoding": "jsonParsed"}])["value"] if holder_addresses else []

    return {
        "mint": mint,
        "mint_account": mint_account["value"],
        "largest": largest,
        "holder_accounts": holder_accounts,
        "dex": get_json(DEXSCREENER_URL.format(mint=mint)),
        "rugcheck": get_json(RUGCHECK_URL.format(mint=mint)),
    }


# ---------------------------------------------------------------------------
# Scoring. Each check adds risk points and a reason you can read.
# ---------------------------------------------------------------------------

class Report:
    def __init__(self):
        self.points = 0
        self.findings = []  # (level, points, message)

    def flag(self, level, points, message):
        self.points += points
        self.findings.append((level, points, message))

    def note(self, message):
        self.findings.append(("INFO", 0, message))

    @property
    def score(self):
        return min(self.points, 100)

    @property
    def verdict(self):
        if self.score >= 75:
            return "EXTREME RISK"
        if self.score >= 50:
            return "HIGH RISK"
        if self.score >= 25:
            return "MEDIUM RISK"
        return "LOW RISK (fewer red flags, still not 'safe')"


def check_token_settings(data, report):
    """Can the creator print more tokens, freeze yours, or take a cut?"""
    account = data["mint_account"]
    info = account["data"]["parsed"]["info"]
    program = account.get("owner")

    if program not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        report.flag("CRITICAL", 100, "This address isn't a normal token mint.")
        return

    if info.get("mintAuthority"):
        report.flag("CRITICAL", 30, "Mint authority is still active: the creator can print unlimited new tokens and dump them on you.")
    else:
        report.note("Mint authority revoked: no new tokens can be created.")

    if info.get("freezeAuthority"):
        report.flag("CRITICAL", 30, "Freeze authority is still active: the creator can freeze your tokens so you can't sell (a honeypot).")
    else:
        report.note("Freeze authority revoked: nobody can freeze your tokens.")

    # Token-2022 "extensions" can hide nasty features.
    for ext in info.get("extensions", []) or []:
        name = ext.get("extension")
        state = ext.get("state") or {}
        if name == "permanentDelegate" and state.get("delegate"):
            report.flag("CRITICAL", 40, "Permanent delegate: someone can move or burn tokens straight out of YOUR wallet.")
        elif name == "nonTransferable":
            report.flag("CRITICAL", 50, "Non-transferable token: you would never be able to sell it.")
        elif name == "pausableConfig":
            report.flag("CRITICAL", 30, "Pausable token: transfers (including your sell) can be switched off.")
        elif name == "defaultAccountState" and state.get("accountState") == "frozen":
            report.flag("CRITICAL", 30, "New holders start frozen by default: a classic honeypot setup.")
        elif name == "transferHook" and state.get("programId"):
            report.flag("WARNING", 20, "Transfer hook: custom code runs on every transfer and could block sells.")
        elif name == "transferFeeConfig":
            fee = (state.get("newerTransferFee") or {}).get("transferFeeBasisPoints", 0)
            if fee and fee > 0:
                points = 25 if fee >= 500 else 10
                report.flag("WARNING", points, f"Transfer tax of {fee / 100:.2f}% on every buy and sell.")


def check_holders(data, report):
    """Is the supply concentrated in a handful of wallets?"""
    info = data["mint_account"]["data"]["parsed"]["info"]
    supply = int(info.get("supply", "0"))
    if supply == 0:
        report.flag("WARNING", 10, "Token supply is zero, which is very unusual.")
        return

    wallet_shares, program_share = [], 0.0
    for holder, account in zip(data["largest"], data["holder_accounts"]):
        share = int(holder["amount"]) / supply * 100
        owner = None
        if account and isinstance(account.get("data"), dict):
            owner = account["data"].get("parsed", {}).get("info", {}).get("owner")
        if owner and not is_on_curve(owner):
            program_share += share  # a pool, bonding curve or locker, not a person
        else:
            wallet_shares.append(share)

    wallet_shares.sort(reverse=True)
    top1 = wallet_shares[0] if wallet_shares else 0
    top10 = sum(wallet_shares[:10])

    if program_share:
        report.note(f"{program_share:.1f}% sits in program-controlled accounts (liquidity pools, bonding curves or lockers). Not counted as whales.")

    if top1 > 20:
        report.flag("CRITICAL", 20, f"One wallet holds {top1:.1f}% of the supply. It could crash the price on its own.")
    elif top1 > 10:
        report.flag("WARNING", 10, f"The biggest wallet holds {top1:.1f}% of the supply.")

    if top10 > 50:
        report.flag("CRITICAL", 20, f"The top 10 wallets hold {top10:.1f}% of the supply between them.")
    elif top10 > 30:
        report.flag("WARNING", 10, f"The top 10 wallets hold {top10:.1f}% of the supply.")
    else:
        report.note(f"Top 10 wallets hold {top10:.1f}%, which is reasonably spread out.")


# Only trust pools where this token trades against SOL or USDC. Scam and junk pools
# (odd quote tokens, fake prices) are skipped unless nothing else exists.
TRUSTED_QUOTES = {
    "So11111111111111111111111111111111111111112",   # wrapped SOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
}


def _liq(pair):
    return (pair.get("liquidity") or {}).get("usd") or 0


def consistent_pairs(dex, mint=None):
    """A broken pool can report a wildly wrong price, which also inflates its
    'liquidity'. Take the median price across trusted pools, drop pools more
    than 2x away from it, and keep the pools that agree with each other."""
    pairs = dex if isinstance(dex, list) else (dex or {}).get("pairs") or []
    pairs = [p for p in pairs if p]
    if not pairs:
        return []
    trusted = [p for p in pairs
               if (mint is None or (p.get("baseToken") or {}).get("address") == mint)
               and (p.get("quoteToken") or {}).get("address") in TRUSTED_QUOTES]
    pool = trusted or pairs
    priced = [p for p in pool if float(p.get("priceUsd") or 0) > 0]
    if len(priced) < 2:
        return pool
    prices = sorted(float(p["priceUsd"]) for p in priced)
    median = prices[(len(prices) - 1) // 2]  # lower middle: bad prices are usually inflated
    return [p for p in priced if median / 2 <= float(p["priceUsd"]) <= median * 2]


def best_pair(dex, mint=None):
    """Pick the deepest pool among those whose prices agree."""
    ok = consistent_pairs(dex, mint)
    return max(ok, key=_liq) if ok else None


def check_market(data, report, now=None):
    """Liquidity, age and whether people are dumping."""
    if data["dex"] is None:
        report.note("DexScreener didn't respond, so market checks were skipped.")
        return
    pair = best_pair(data["dex"], data.get("mint"))
    total_liquidity = sum(_liq(p) for p in consistent_pairs(data["dex"], data.get("mint")))
    if pair is None:
        report.flag("WARNING", 25, "No trading pair found on any DEX: you couldn't easily sell even if you bought.")
        return

    liquidity = total_liquidity
    market_cap = pair.get("marketCap") or pair.get("fdv") or 0

    if liquidity < 5_000:
        report.flag("CRITICAL", 20, f"Liquidity is only ${liquidity:,.0f}. A $100 sell would move the price a lot.")
    elif liquidity < 20_000:
        report.flag("WARNING", 10, f"Liquidity is thin at ${liquidity:,.0f}.")
    else:
        report.note(f"Liquidity: ${liquidity:,.0f}.")

    if market_cap and liquidity and liquidity < 1_000_000 and liquidity / market_cap < 0.02:
        # Only matters for small tokens; big ones trade mostly on exchanges.
        report.flag("WARNING", 10, f"Liquidity is under 2% of the ${market_cap:,.0f} market cap, so the price is easy to push around.")

    created_ms = pair.get("pairCreatedAt")
    if created_ms:
        now = now or time.time()
        age_hours = (now - created_ms / 1000) / 3600
        if age_hours < 1:
            report.flag("WARNING", 15, f"Brand new: trading started {age_hours * 60:.0f} minutes ago. Most rugs happen in the first hours.")
        elif age_hours < 24:
            report.flag("WARNING", 8, f"Young token: {age_hours:.1f} hours old.")
        else:
            report.note(f"Trading for {age_hours / 24:.1f} days.")

    h1 = (pair.get("txns") or {}).get("h1") or {}
    buys, sells = h1.get("buys", 0), h1.get("sells", 0)
    if sells > 2 * max(buys, 1) and sells >= 20:
        report.flag("WARNING", 10, f"Heavy selling in the last hour: {sells} sells vs {buys} buys.")
    elif buys or sells:
        report.note(f"Last hour: {buys} buys, {sells} sells.")

    report.note(f"Main market: {pair.get('dexId', '?')} | price ${pair.get('priceUsd', '?')} | {pair.get('url', '')}")


def check_rugcheck(data, report):
    """Fold in RugCheck.xyz's own 'danger' findings as a second opinion."""
    rc = data["rugcheck"]
    if not rc:
        report.note("RugCheck.xyz didn't respond, so its second opinion was skipped.")
        return
    dangers = [r for r in rc.get("risks") or [] if r.get("level") == "danger"]
    for risk in dangers[:2]:  # cap at +20 so it can't dominate our own checks
        report.flag("WARNING", 10, f"RugCheck flags: {risk.get('name')} - {risk.get('description', '')}".strip(" -"))
    if "score_normalised" in rc:
        report.note(f"RugCheck's own risk score: {rc['score_normalised']}/100 (higher = riskier).")
    if rc.get("lpLockedPct") is not None:
        report.note(f"RugCheck says {rc['lpLockedPct']:.0f}% of liquidity is locked or burned.")


def analyse(data, now=None):
    report = Report()
    check_token_settings(data, report)
    check_holders(data, report)
    check_market(data, report, now=now)
    check_rugcheck(data, report)
    return report


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

ICONS = {"CRITICAL": "[!!]", "WARNING": "[! ]", "INFO": "[  ]"}


def print_report(mint, report):
    print()
    print(f"Token:   {mint}")
    print(f"Score:   {report.score}/100  ->  {report.verdict}")
    print("-" * 60)
    order = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
    for level, points, message in sorted(report.findings, key=lambda f: order[f[0]]):
        tag = f"+{points}" if points else "  "
        print(f"{ICONS[level]} {tag:>4}  {message}")
    print("-" * 60)
    print("A low score means fewer known red flags, not 'safe'. Never more than you can afford to lose.")
    print()


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    as_json = "--json" in sys.argv
    if len(args) != 1:
        print("Usage: python rug_check.py <TOKEN_ADDRESS> [--json]")
        sys.exit(1)

    mint = args[0].strip()
    if not is_valid_address(mint):
        print("That doesn't look like a Solana address. It should be 32-44 letters and numbers.")
        sys.exit(1)

    try:
        data = fetch_all(mint)
    except (requests.RequestException, RuntimeError) as error:
        print(f"Couldn't fetch data: {error}")
        sys.exit(2)

    report = analyse(data)
    if as_json:
        print(json.dumps({
            "mint": mint,
            "score": report.score,
            "verdict": report.verdict,
            "findings": [{"level": l, "points": p, "message": m} for l, p, m in report.findings],
        }, indent=2))
    else:
        print_report(mint, report)


if __name__ == "__main__":
    main()
