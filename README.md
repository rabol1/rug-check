# Memecoin scanner: Phase 1, the rug checker

Paste in a Solana token address and get a risk score from 0 to 100, with a plain-English reason for every point.

It only **reads** public data. It never connects to a wallet, never buys anything and never needs a private key.

> A low score means none of the scam patterns it knows about were found. It does **not** mean "safe" or "buy". Just for fun, and only with money you can afford to lose.

---

## What it checks

| Check | Why it matters |
|---|---|
| Mint authority | If it's still on, the creator can print new tokens and dump them on you |
| Freeze authority | If it's still on, the creator can freeze your tokens so you can't sell |
| Token-2022 extras | Hidden taxes, "permanent delegate" (they can take tokens from your wallet), pausable transfers |
| Holder concentration | One or a few wallets holding a big share can crash the price |
| Liquidity | Thin liquidity means even small sells move the price a lot |
| Age | Most rugs happen in the first few hours |
| Buy/sell flow | Heavy selling in the last hour can mean insiders are leaving |
| RugCheck.xyz | A second opinion from a dedicated scam checker |

Pools, bonding curves and liquidity lockers are recognised automatically, so they aren't counted as whales.

**Score guide:** 0-24 low · 25-49 medium · 50-74 high · 75-100 extreme

---

## Setup: free, in your browser, no server needed yet

Phase 1 doesn't need to run 24/7, so start with **GitHub Codespaces**. It's a free computer in your browser, and a free account includes about 60 hours a month on the smallest size.

### 1. Make a GitHub account
Sign up at github.com if you don't have an account.

### 2. Create a private repository
- Click **+** (top right) → **New repository**
- Name it `memecoin-scanner` and choose **Private**
- Tick **Add a README file**, then click **Create repository**

### 3. Upload the files
- Click **Add file** → **Upload files**
- Drag in `rug_check.py` and `requirements.txt`
- Click **Commit changes**

### 4. Open a Codespace
- Click the green **Code** button → **Codespaces** tab → **Create codespace on main**
- After a minute you'll see an editor with a **terminal** at the bottom. That's where you type the commands below.

### 5. Install the one library it needs
```
pip install -r requirements.txt
```

### 6. Try it on a well-known token
This is BONK, an established memecoin, so expect a low score:
```
python rug_check.py DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263
```
Then try a brand-new launch. Copy any fresh token address from dexscreener.com (Solana → New pairs) and watch the red flags light up.

### 7. Optional: a free Helius key (recommended)
The public Solana server is slow and often says "too many requests". A free key from helius.dev fixes that:
1. Sign up at helius.dev and copy your **mainnet RPC URL**
2. In your Codespace, go to GitHub → **Settings** → **Codespaces** → **Secrets** → **New secret**
   - Name: `SOLANA_RPC_URL`
   - Value: your Helius URL
   - Repository access: `memecoin-scanner`
3. Restart the Codespace. The script picks the key up automatically.

Storing it as a secret means the key never sits in your code. Don't paste it into chats, including this one.

### 8. Stop the Codespace when you're done
Your free hours only count while it's running. Click **Codespaces** (bottom left) → **Stop current codespace**. It also stops by itself after 30 minutes idle.

---

## Other ways to run it
- `python rug_check.py <ADDRESS> --json` gives machine-readable output. Phase 2 will use this.

## If something goes wrong
| Message | Fix |
|---|---|
| `doesn't look like a Solana address` | Check you copied the full token (mint) address, not a pair or wallet address |
| `keeps rate-limiting us` | Add a Helius key (step 7) |
| `No account found` | Wrong address, or not a Solana token |
| `DexScreener / RugCheck didn't respond` | Those checks are skipped; the rest still works. Try again in a minute |

---

## Your risk rules (used from Phase 3)
- Max per trade: **$100**
- Daily loss cap: **$1,000** (worth reconsidering. That's 10 losing trades in a row in a single day)

## Roadmap
1. ✅ Rug checker (this)
2. Watch new launches automatically and send Telegram alerts. **This is when you need a small 24/7 server.**
3. Paper trading and backtesting with your risk rules, no real money involved
4. Real trades, only if phase 3 shows an edge, from a separate burner wallet
