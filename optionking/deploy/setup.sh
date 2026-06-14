#!/bin/bash
# OptionKing — EC2 Ubuntu 22.04 setup script
# Run this ONCE on the server after first SSH login
set -e

echo "=== OptionKing Server Setup ==="

# System update
sudo apt-get update -y && sudo apt-get upgrade -y

# Python 3.11 + pip + essentials
sudo apt-get install -y python3.11 python3.11-pip python3.11-venv \
     python3-pip git unzip curl tzdata

# Set timezone to IST
sudo timedatectl set-timezone Asia/Kolkata
echo "Timezone: $(timedatectl | grep 'Time zone')"

# Create app directory
sudo mkdir -p /opt/optionking
sudo chown ubuntu:ubuntu /opt/optionking

# Python virtual environment
python3.11 -m venv /opt/optionking/venv
source /opt/optionking/venv/bin/activate

# Install Python dependencies
pip install --upgrade pip
pip install NorenRestApiPy pandas numpy pyotp websocket-client pyyaml streamlit

echo "=== Setup complete ==="
echo "Next: run deploy.sh from your Mac to push the bot code"
