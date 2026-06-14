#!/bin/bash
# Stop the bot on EC2 (run from your Mac)
EC2_IP="52.66.147.239"
PEM_FILE="~/Downloads/optionking.pem"
PEM_FILE="${PEM_FILE/#\~/$HOME}"
ssh -i "$PEM_FILE" ubuntu@$EC2_IP "sudo systemctl stop optionking && echo 'Bot stopped'"
