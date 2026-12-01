"""MPU6050 over I2C (smbus2): roof angle + relative gust index.

Registers (datasheet): PWR_MGMT_1 0x6B, ACCEL_CONFIG 0x1C, ACCEL_XOUT_H 0x3B (6 bytes, big-endian int16),
WHO_AM_I 0x75 (= 0x68). Accel scale +-2 g -> 16384 LSB/g.

angle  : tilt of the roof panel from the accelerometer, low-pass filtered (deg)
gust   : RMS of the high-passed acceleration magnitude over a 2 s window, divided by a calm-day baseline
         (1.0 = calm). Only meaningful while the roof is open and not moving.
"""
import logging
import math
import random
import threading
import time
from collections import deque

log = logging.getLogger("mpu6050")

PWR_MGMT_1, ACCEL_CONFIG, GYRO_CONFIG, ACCEL_XOUT_H, WHO_AM_I = 0x6B, 0x1C, 0x1B, 0x3B, 0x75


class MPU6050:
    def __init__(self, cfg: dict, mock: bool = False):
        c = cfg["mpu6050"]
        self.enabled = c["enabled"]
        self.mock = mock
        self.axis = c["axis"]
        self.hz = c["sample_hz"]
        self.baseline = max(1e-4, float(c["gust_baseline_rms"]))
        self.angle: float | None = None
        self.raw_rms: float | None = None
        self.ok = False
        self._bus = None
        self._addr = c["address"]
        self._hp = None
        self._win = deque(maxlen=int(self.hz * 2))
        self._lock = threading.Lock()
        self.mock_target = 80.0  # used in mock mode to follow the servo
        # mount "roof": sensor rides on the moving panel (angle = panel angle, gust = vibration RMS)
        # mount "wind_vane": sensor hangs on a hinged plate in the wind; angle from the calm rest
        # vector = wind push, gust = std of that angle over 3 s / vane_baseline_deg (1.0 = calm)
        self.wind_vane = c.get("mount", "roof") == "wind_vane"
        self.rest = tuple(c.get("rest_vector") or (0.0, 0.0, 1.0))
        self.vane_baseline = max(0.05, float(c.get("vane_baseline_deg", 1.0)))
        self.tilt_deg: float | None = None
        self._tilt_win = deque(maxlen=int(self.hz * 3))
        if not self.enabled:
            return
        if mock:
            self.ok = True
            self.angle = 80.0
            return
        try:
            from smbus2 import SMBus
            self._bus = SMBus(c["bus"])
            who = self._bus.read_byte_data(self._addr, WHO_AM_I)
            self._bus.write_byte_data(self._addr, PWR_MGMT_1, 0x00)    # wake up
            self._bus.write_byte_data(self._addr, ACCEL_CONFIG, 0x00)  # +-2 g
            self._bus.write_byte_data(self._addr, GYRO_CONFIG, 0x00)   # +-250 dps
            self.ok = True
            log.info("MPU6050 found at 0x%02x (WHO_AM_I=0x%02x)", self._addr, who)
        except Exception as e:
            log.warning("MPU6050 not available: %s", e)

    def read_accel_g(self) -> tuple[float, float, float]:
        if self.mock:
            n = random.gauss
            a = math.radians(self.angle or 0)
            return math.sin(a) + n(0, 0.01), 0.0 + n(0, 0.01), math.cos(a) + n(0, 0.01)
        d = self._bus.read_i2c_block_data(self._addr, ACCEL_XOUT_H, 6)

        def s16(hi, lo):
            v = (hi << 8) | lo
            return v - 65536 if v > 32767 else v
        return s16(d[0], d[1]) / 16384.0, s16(d[2], d[3]) / 16384.0, s16(d[4], d[5]) / 16384.0

    @staticmethod
    def tilt(ax, ay, az, axis="pitch") -> float:
        if axis == "roll":
            return math.degrees(math.atan2(ay, math.sqrt(ax * ax + az * az)))
        return math.degrees(math.atan2(ax, math.sqrt(ay * ay + az * az)))

    def _loop(self):
        period = 1.0 / self.hz
        while True:
            t0 = time.time()
            try:
                if self.mock and self.angle is not None:
                    self.angle += max(-4.0, min(4.0, self.mock_target - self.angle))  # follow servo
                ax, ay, az = self.read_accel_g()
                ang = self.tilt(ax, ay, az, self.axis)
                mag = math.sqrt(ax * ax + ay * ay + az * az)
                self._hp = mag if self._hp is None else 0.95 * self._hp + 0.05 * mag  # slow average
                with self._lock:
                    if not self.mock:
                        self.angle = ang if self.angle is None else 0.8 * self.angle + 0.2 * ang
                    self._win.append(mag - self._hp)
                    if self.wind_vane:
                        self._vane_update(ax, ay, az)
                    if len(self._win) >= self.hz:
                        self.raw_rms = math.sqrt(sum(x * x for x in self._win) / len(self._win))
                self.ok = True
            except OSError as e:
                if self.ok:
                    log.warning("MPU6050 read error: %s", e)
                self.ok = False
            time.sleep(max(0.0, period - (time.time() - t0)))

    def start(self):
        if self.enabled and (self.ok or self.mock):
            threading.Thread(target=self._loop, daemon=True, name="mpu6050").start()

    def gust_index(self) -> float | None:
        with self._lock:
            if self.wind_vane:
                if len(self._tilt_win) < self.hz:
                    return None
                m = sum(self._tilt_win) / len(self._tilt_win)
                sd = math.sqrt(sum((x - m) ** 2 for x in self._tilt_win) / len(self._tilt_win))
                return round(sd / self.vane_baseline, 2)
            return None if self.raw_rms is None else round(self.raw_rms / self.baseline, 2)

    def wind_tilt(self) -> float | None:
        """Wind-vane mode: how far the hanging vane is pushed from its calm rest position (deg)."""
        return None if self.tilt_deg is None else round(self.tilt_deg, 1)

    def _vane_update(self, ax, ay, az):
        r = self.rest
        n = math.sqrt(ax * ax + ay * ay + az * az) * math.sqrt(sum(v * v for v in r))
        if n == 0:
            return
        cos = max(-1.0, min(1.0, (ax * r[0] + ay * r[1] + az * r[2]) / n))
        d = math.degrees(math.acos(cos))
        self.tilt_deg = d if self.tilt_deg is None else 0.7 * self.tilt_deg + 0.3 * d
        self._tilt_win.append(self.tilt_deg)

    def reset_gust(self):
        with self._lock:
            self._win.clear()
            self.raw_rms = None
            self._tilt_win.clear()
