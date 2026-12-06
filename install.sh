#!/usr/bin/env bash
# Memecoin scanner installer for a fresh Ubuntu server.
# Run as root:  curl -fsSL https://raw.githubusercontent.com/rabol1/rug-check/main/install.sh | bash
# Safe to run again: it updates the code and keeps your settings.
set -euo pipefail

REPO="${REPO:-rabol1/rug-check}"
DIR=/opt/scanner
RAW="https://raw.githubusercontent.com/$REPO/main"
say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
ask() { local reply; read -r -p "$1" reply </dev/tty; printf '%s' "$reply"; }

say "Installing system packages (a minute or two)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv curl fail2ban >/dev/null
systemctl enable --now fail2ban >/dev/null 2>&1 || true

say "Downloading the scanner from github.com/$REPO"
id scanner >/dev/null 2>&1 || useradd --system --home "$DIR" --shell /usr/sbin/nologin scanner
mkdir -p "$DIR"
for f in rug_check.py scanner.py; do
  curl -fsSL "$RAW/$f" -o "$DIR/$f" || { echo "Couldn't download $f. Is it uploaded to the $REPO repository?"; exit 1; }
done

say "Setting up Python"
[ -d "$DIR/venv" ] || python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q requests websockets

if [ ! -f "$DIR/.env" ]; then
  say "Settings (paste with a long-press or Ctrl+Shift+V, then press Enter)"
  BOT=$(ask "Telegram bot token from BotFather: ")
  RPC=$(ask "Helius RPC URL (https://mainnet.helius-rpc.com/?api-key=...): ")
  cat > "$DIR/.env" <<EOF
TELEGRAM_BOT_TOKEN=$BOT
TELEGRAM_CHAT_ID=
SOLANA_RPC_URL=$RPC
CHECKER_URL=https://${REPO%%/*}.github.io/${REPO##*/}/
# Filters: alert only when ALL are met
MAX_RUG_SCORE=30
MIN_MOMENTUM=50
MIN_LIQUIDITY_USD=15000
# Check each graduated coin after 3 and 15 minutes
CHECK_DELAYS_SECONDS=180,900
SUMMARY_EVERY_HOURS=24
EOF
fi
chown -R scanner:scanner "$DIR"
chmod 600 "$DIR/.env"

if ! grep -q '^TELEGRAM_CHAT_ID=[-0-9]' "$DIR/.env"; then
  say "Linking Telegram"
  echo "In Telegram, open your bot and press Start (or send it 'hi')."
  for attempt in 1 2 3; do
    ask "Done? Press Enter... " >/dev/null
    OUT=$(cd "$DIR" && sudo -u scanner "$DIR/venv/bin/python" scanner.py --find-chat-id 2>&1 || true)
    CHAT=$(printf '%s' "$OUT" | grep -oE 'chat id is: -?[0-9]+' | grep -oE -- '-?[0-9]+$' || true)
    if [ -n "$CHAT" ]; then
      sed -i "s/^TELEGRAM_CHAT_ID=.*/TELEGRAM_CHAT_ID=$CHAT/" "$DIR/.env"
      echo "Found your chat."
      break
    fi
    echo "$OUT"
  done
fi

say "Sending a test alert"
(cd "$DIR" && sudo -u scanner "$DIR/venv/bin/python" scanner.py --test-alert)

say "Starting the scanner (it restarts by itself if it crashes or the server reboots)"
cat > /etc/systemd/system/scanner.service <<EOF
[Unit]
Description=Memecoin graduation scanner
After=network-online.target
Wants=network-online.target

[Service]
User=scanner
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python -u scanner.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now scanner >/dev/null 2>&1
systemctl restart scanner
sleep 3
systemctl --no-pager --lines=5 status scanner || true

say "All done! You should get a 'Scanner started' message in Telegram."
echo "Watch it live:    journalctl -u scanner -f      (Ctrl+C to stop watching)"
echo "Change filters:   nano $DIR/.env   then   systemctl restart scanner"
