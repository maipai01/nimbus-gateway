"""Live hardware check: python3 -m nimbus_gateway.tools.hwcheck [seconds]

Prints rain / reed / button / MPU6050 every 0.5 s, blinks the LED once, and takes one photo.
"""
import sys
import time

from .. import config
from ..hardware import Hardware
from ..mpu6050 import MPU6050


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 20
    cfg = config.load()
    hw = Hardware(cfg)
    mpu = MPU6050(cfg, mock=hw.mock)
    mpu.start()
    print(f"gateway_id={cfg['gateway_id']}  mock={hw.mock}  mpu6050={'OK' if mpu.ok else 'NOT FOUND'}")
    if hw.red:
        print("LED: blinking 3x ...")
        hw.red.blink(on_time=0.3, off_time=0.3, n=3, background=False)
    try:
        from ..camera import Camera
        cam = Camera({**cfg, "mock": hw.mock})
        if cam.enabled:
            data = cam.capture_jpeg()
            open("hwcheck.jpg", "wb").write(data)
            print(f"camera: OK, saved hwcheck.jpg ({len(data) // 1024} KB)")
    except Exception as e:
        print("camera: FAILED", e)
    print("Wet the rain plate, move the magnet, press the button, tilt the MPU6050 ...  (Ctrl+C to stop)")
    end = time.time() + secs
    while time.time() < end:
        btn = None if hw.button is None else hw.button.is_active
        ang = None if mpu.angle is None else round(mpu.angle, 1)
        print(f"rain={'WET' if hw.is_wet() else 'dry'}  reed={'CLOSED' if hw.reed_closed() else 'open'}  "
              f"button={'PRESSED' if btn else '-'}  angle={ang}  gust_rms={mpu.raw_rms and round(mpu.raw_rms, 4)}  "
              f"gust_index={mpu.gust_index()}", flush=True)
        time.sleep(0.5)


if __name__ == "__main__":
    main()
