#!/bin/bash
# Stream live bot logs from EC2 (run from your Mac)
EC2_IP="52.66.147.239"
PEM_FILE="~/Downloads/optionking.pem"
PEM_FILE="${PEM_FILE/#\~/$HOME}"
ssh -i "$PEM_FILE" ubuntu@$EC2_IP "tail -f /opt/optionking/logs/bot_stdout_\$(date +%Y%m%d).log"
