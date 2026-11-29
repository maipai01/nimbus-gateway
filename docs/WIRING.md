# Nimbus Gateway — Wiring (Raspberry Pi 5)

All modules run on **3.3 V** (Pi GPIO is NOT 5 V tolerant). Pin numbers: BCM (GPIO) / physical header pin.

Tip: run Pi pin 1 (3.3 V) to the breadboard **+** rail and Pi pin 6 (GND) to the **−** rail,
then power every module from the rails.

| Part | Module pin | Pi pin |
|------|-----------|--------|
| **MPU6050** (I2C, addr 0x68) | VCC | 3.3 V (rail) |
| | GND | GND (rail) |
| | SDA | **GPIO 2** / pin 3 |
| | SCL | **GPIO 3** / pin 5 |
| | AD0, INT, XDA, XCL | not connected |
| **Raindrop module (MH-RD)** — control board, not the plate | VCC | 3.3 V (rail) |
| | GND | GND (rail) |
| | DO | **GPIO 27** / pin 13 |
| | AO | not connected (Pi has no ADC) |
| **KY-021 reed switch** | `-` | GND (rail) |
| | middle | 3.3 V (rail) |
| | `S` | **GPIO 24** / pin 18 |
| **Button module** (3 pins) | `-` / GND | GND (rail) |
| | `+` / VCC | 3.3 V (rail) |
| | `S` / OUT | **GPIO 22** / pin 15 |
| **Red LED** | long leg (+) → **220–330 Ω resistor** → | **GPIO 5** / pin 29 |
| | short leg (−) | GND (rail) |
| **Servo** (later) | signal (orange/yellow) | **GPIO 18** / pin 12 |
| | + (red) | **external 5 V** supply (not the Pi 3.3 V) |
| | − (brown/black) | external supply GND **and** Pi GND (common ground) |

Notes
- Raindrop: turn the blue potentiometer so the DO LED switches when a few drops land on the plate.
  Dry = HIGH, wet = LOW (the gateway handles the inversion).
- Reed: magnet near the reed = closed. Mount the reed on the frame and the magnet on the roof
  so they meet when the roof is fully closed.
- MPU6050: mount it flat on the moving roof panel. Calibrate once (see README) so the
  gateway knows the open/closed angles.
- If the button is a bare 4-leg switch instead of a module: one leg to GPIO 22, the diagonal leg to GND
  (internal pull-up is enabled).

Check everything after wiring:
```
ssh admin@<pi-ip>
cd ~/nimbus-gateway && python3 -m nimbus_gateway.tools.hwcheck
```
