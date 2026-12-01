"""Calibration: python3 -m nimbus_gateway.tools.calibrate {open|closed|gust}

open   : put the roof fully OPEN, run -> saves cover.open_deg
closed : put the roof fully CLOSED, run -> saves cover.closed_deg
gust   : roof open, no wind, nobody touching it -> measures 20 s and saves mpu6050.gust_baseline_rms
vane   : MPU6050 hanging on the wind vane, no wind -> saves the rest vector + calm swing baseline
Stop the gateway service first:  sudo systemctl stop nimbus-gateway
"""
import statistics
import sys
import time

from .. import config
from ..mpu6050 import MPU6050


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what not in ("open", "closed", "gust", "vane"):
        sys.exit(__doc__)
    cfg = config.load()
    mpu = MPU6050(cfg)
    if not mpu.ok:
        sys.exit("MPU6050 not found on I2C (check wiring, run: i2cdetect -y 1)")
    if what == "vane":
        return calibrate_vane(cfg, mpu)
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


def calibrate_vane(cfg: dict, mpu: MPU6050):
    """Wind vane hanging still: average gravity vector = rest position, then the calm swing (std of
    the tilt) becomes the gust baseline."""
    print("keep the vane still (no wind, nobody touching it): measuring 5 s ...")
    xs = []
    end = time.time() + 5
    while time.time() < end:
        xs.append(mpu.read_accel_g())
        time.sleep(0.02)
    rest = [round(sum(v[i] for v in xs) / len(xs), 4) for i in range(3)]
    mpu.rest, mpu.wind_vane = tuple(rest), True
    mpu.start()
    print("measuring calm swing 15 s ...")
    time.sleep(3.5)
    sds = []
    end = time.time() + 15
    mpu.vane_baseline = 1.0
    while time.time() < end:
        g = mpu.gust_index()  # = std in degrees while baseline is 1.0
        if g is not None:
            sds.append(g)
        time.sleep(0.2)
    base = round(max(0.3, statistics.median(sds) * 2), 2)  # x2 headroom so calm air reads ~0.5
    config.save_cover_calibration(cfg, **{"mpu6050.mount": "wind_vane", "mpu6050.rest_vector": rest,
                                          "mpu6050.vane_baseline_deg": base})
    print(f"saved mpu6050.rest_vector = {rest}, vane_baseline_deg = {base}")


if __name__ == "__main__":
    main()
