"""Calibration: python3 -m nimbus_gateway.tools.calibrate {open|closed|gust}

open   : put the roof fully OPEN, run -> saves cover.open_deg
closed : put the roof fully CLOSED, run -> saves cover.closed_deg
gust   : roof open, no wind, nobody touching it -> measures 20 s and saves mpu6050.gust_baseline_rms
Stop the gateway service first:  sudo systemctl stop nimbus-gateway
"""
import statistics
import sys
import time

from .. import config
from ..mpu6050 import MPU6050


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what not in ("open", "closed", "gust"):
        sys.exit(__doc__)
    cfg = config.load()
    mpu = MPU6050(cfg)
    if not mpu.ok:
        sys.exit("MPU6050 not found on I2C (check wiring, run: i2cdetect -y 1)")
    mpu.start()
    secs = 20 if what == "gust" else 3
    print(f"measuring {secs} s ...")
    time.sleep(2.5)
    angles, rms = [], []
    end = time.time() + secs
    while time.time() < end:
        angles.append(mpu.angle)
        if mpu.raw_rms is not None:
            rms.append(mpu.raw_rms)
        time.sleep(0.1)
    if what == "gust":
        base = round(statistics.median(rms), 5)
        config.save_cover_calibration(cfg, **{"mpu6050.gust_baseline_rms": base})
        print(f"saved mpu6050.gust_baseline_rms = {base}")
    else:
        ang = round(statistics.median(angles), 1)
        config.save_cover_calibration(cfg, **{f"cover.{what}_deg": ang})
        print(f"saved cover.{what}_deg = {ang}")


if __name__ == "__main__":
    main()
