# nimbus-gateway

Raspberry Pi 5 gateway for **Nimbus Pro** (Debian 13 / Raspberry Pi OS trixie, Python 3.13, gpiozero + lgpio).

| Part | Interface | Code |
|------|-----------|------|
| MH-RD raindrop module | GPIO 27 (digital) | `hardware.py` |
| KY-021 reed switch (roof closed) | GPIO 24 | `hardware.py` |
| MPU6050 (roof angle + gust index) | **I2C** 0x68, GPIO 2/3 | `mpu6050.py` (smbus2, raw registers) |
| Button (laundry start / hold = stop) | GPIO 22 | `main.py` |
| Red LED (status) / buzzer (optional) | GPIO 5 / 23 | `hardware.py` |
| Servo (roof) | GPIO 18 | `cover.py` (Safe-Close state machine) |
| Camera Module 3 | CSI, picamera2 | `camera.py` (HTTP upload every 90 s / on demand) |
| ESP32 Sensor Nodes | BLE (bleak) | `ble.py` → `nimbus/node/{id}/telemetry` |

Wiring: [docs/WIRING.md](docs/WIRING.md) · Topics: [docs/CONTRACT.md](docs/CONTRACT.md)

**Safety lives on the gateway:** `safe_close` = warn (LED + buzzer 3 s) → stepped servo move while watching
the MPU6050 angle (stall → stop, reopen, `cover_blocked`) → verify with reed + angle (`cover_jammed` on
failure). If it rains and the broker is unreachable for 60 s the gateway closes by itself and reports
`offline_close` when it reconnects.

## Install on the Pi

```bash
git clone https://github.com/maipai01/nimbus-gateway ~/nimbus-gateway
cd ~/nimbus-gateway && ./scripts/install.sh
nano .env          # MQTT_PASSWORD=... DEVICE_API_KEY=...   (same values as nimbus-backend/.env)
nano config.yaml   # broker / backend address, pins
sudo systemctl restart nimbus-gateway && journalctl -u nimbus-gateway -f
```

Tools (stop the service first: `sudo systemctl stop nimbus-gateway`):
```bash
python3 -m nimbus_gateway.tools.hwcheck 30          # live readout of every sensor + LED + photo
python3 -m nimbus_gateway.tools.calibrate open      # roof fully open  -> cover.open_deg
python3 -m nimbus_gateway.tools.calibrate closed    # roof fully closed -> cover.closed_deg
python3 -m nimbus_gateway.tools.calibrate gust      # calm, roof open   -> gust baseline
```

Run on a laptop without hardware: `NIMBUS_MOCK=1 python -m nimbus_gateway` (create a file `mock_rain` to fake rain).
