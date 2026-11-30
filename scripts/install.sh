#!/usr/bin/env bash
# Install on Raspberry Pi OS (Debian 13 trixie, Pi 5). Run from the repo folder: ./scripts/install.sh
set -euo pipefail
cd "$(dirname "$0")/.."

sudo apt-get update -q
sudo apt-get install -y -q python3-gpiozero python3-lgpio python3-picamera2 python3-smbus2 i2c-tools \
    python3-paho-mqtt python3-yaml python3-bleak python3-requests python3-pil

# I2C on (MPU6050)
sudo raspi-config nonint do_i2c 0 || true

# BLE: BlueZ's default 420 ms supervision timeout drops the ESP32-S3 link right after it is made
# (HCI status 0x3e). 4 s (units of 10 ms) lets it settle.
sudo sed -i 's/^#\?ConnectionSupervisionTimeout=.*/ConnectionSupervisionTimeout=400/' /etc/bluetooth/main.conf
sudo systemctl restart bluetooth

[ -f config.yaml ] || cp config.example.yaml config.yaml
[ -f .env ] || { printf 'MQTT_PASSWORD=\nDEVICE_API_KEY=\n' > .env; chmod 600 .env; echo "fill in .env"; }

sudo sed "s|/home/admin/nimbus-gateway|$PWD|; s|User=admin|User=$USER|" systemd/nimbus-gateway.service \
    | sudo tee /etc/systemd/system/nimbus-gateway.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable nimbus-gateway
echo "done. start with: sudo systemctl restart nimbus-gateway && journalctl -u nimbus-gateway -f"
