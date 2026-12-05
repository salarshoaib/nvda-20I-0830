#!/bin/sh
# One-time setup of an always-on Ubuntu 22.04/24.04 VM (e.g. Oracle Cloud Always Free Ampere A1, arm64, 4 OCPU/24 GB)
# for the 10-day replay. Run as a sudo-capable user:  curl -fsSL <raw url>/deploy/setup_vm.sh | sh
set -eu
REPO=https://github.com/salarshoaib/nvda-20I-0830.git
DIR=/opt/nvda-20I-0830
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl git chrony
sudo systemctl enable --now chrony                      # keep the clock synced (deadlines are server time anyway)
curl -fsSL https://get.docker.com | sudo sh
sudo systemctl enable --now docker                       # Docker starts at boot
sudo usermod -aG docker "$USER"
sudo git clone "$REPO" "$DIR" && sudo chown -R "$USER" "$DIR"
cd "$DIR" && git checkout final
cp -n .env.example .env && chmod 600 .env
sudo tee /etc/systemd/system/nvda-stack.service >/dev/null <<UNIT
[Unit]
Description=NVDA agent compose stack
After=docker.service network-online.target
Requires=docker.service
[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$DIR
ExecStart=/usr/bin/docker compose up --build -d
ExecStop=/usr/bin/docker compose stop
[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable nvda-stack.service
( crontab -l 2>/dev/null; echo "*/5 * * * * cd $DIR && sh scripts/healthwatch.sh >> $DIR/healthwatch.log 2>&1" ) | crontab -
echo "Now edit $DIR/.env (DATA_MODE=replay, instructor URL/token/session, SLACK_WEBHOOK_URL),"
echo "run: sh scripts/preflight.sh && sudo systemctl start nvda-stack"
