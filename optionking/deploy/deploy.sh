#!/bin/bash
# OptionKing — Deploy from Mac to AWS EC2
# Usage: ./deploy/deploy.sh
# Edit the two lines below with your values before running

EC2_IP="52.66.147.239"
PEM_FILE="~/Downloads/optionking.pem"

# ── Validation ────────────────────────────────────────────────────────────────
if [ "$EC2_IP" = "YOUR_ELASTIC_IP" ]; then
  echo "ERROR: Set EC2_IP in deploy.sh first"
  exit 1
fi

PEM_FILE="${PEM_FILE/#\~/$HOME}"
if [ ! -f "$PEM_FILE" ]; then
  echo "ERROR: .pem file not found at $PEM_FILE"
  exit 1
fi

SSH="ssh -i $PEM_FILE -o StrictHostKeyChecking=no ubuntu@$EC2_IP"
SCP="scp -i $PEM_FILE -o StrictHostKeyChecking=no"

echo "=== Deploying OptionKing to $EC2_IP ==="

# ── Sync code (exclude logs, cache, __pycache__) ─────────────────────────────
rsync -avz --progress \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude 'logs/' \
  --exclude '.git' \
  --exclude 'deploy/' \
  -e "ssh -i $PEM_FILE -o StrictHostKeyChecking=no" \
  "$(dirname "$0")/../" \
  "ubuntu@$EC2_IP:/opt/optionking/"

echo "Code synced."

# ── Install systemd service + timer ──────────────────────────────────────────
$SCP "$(dirname "$0")/optionking.service" ubuntu@$EC2_IP:/tmp/
$SCP "$(dirname "$0")/optionking.timer"   ubuntu@$EC2_IP:/tmp/

$SSH "sudo cp /tmp/optionking.service /etc/systemd/system/ && \
      sudo cp /tmp/optionking.timer   /etc/systemd/system/ && \
      sudo systemctl daemon-reload && \
      sudo systemctl enable optionking.timer && \
      sudo systemctl start  optionking.timer && \
      echo 'Systemd timer enabled and started'"

echo ""
echo "=== Deploy complete ==="
echo "Bot will auto-start at 08:00 IST and stop at 15:35 IST every weekday"
echo ""
echo "Useful commands (SSH into server first):"
echo "  sudo systemctl status optionking        — check if bot is running"
echo "  sudo journalctl -u optionking -f        — live bot logs"
echo "  sudo systemctl start optionking         — start manually"
echo "  sudo systemctl stop  optionking         — stop manually"
echo "  tail -f /opt/optionking/logs/bot*.log   — strategy logs"
