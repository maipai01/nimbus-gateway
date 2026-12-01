"""Safe-Close state machine for the balcony roof (blueprint 4.4). Lives on the gateway so safety
does not depend on the network.

  WARN   : LED danger + buzzer for warn_sec
  MOVE   : stepped servo movement; watch MPU6050 angle every 50 ms.
           If the angle changes < stall_min_change_deg within stall_window_sec before reaching the
           target -> stop, reopen, event cover_blocked
  VERIFY : reed closed and/or angle within +-tolerance of closed_deg -> success, else cover_jammed
"""
import logging
import threading
import time

from .hardware import Hardware, LedIndicator, beep
from .mpu6050 import MPU6050

log = logging.getLogger("cover")


class CoverController:
    def __init__(self, cfg: dict, hw: Hardware, mpu: MPU6050, led: LedIndicator, emit_event, emit_ack):
        self.c = cfg["cover"]
        self.sv = cfg["servo"]
        self.hw, self.mpu, self.led = hw, mpu, led
        self.emit_event, self.emit_ack = emit_event, emit_ack
        # type "roof": tilting panel, MPU6050 rides on it (angle + stall detection)
        # type "rack": servo folds a drying rack in ("closed") / out ("open"); the reed switch is hit
        #              by a magnet when fully folded. The MPU6050 is not on the moving part.
        self.rack = self.c.get("type", "roof") == "rack"
        self.use_angle = not self.rack and not mpu.wind_vane
        self.moving = False
        self.commanded = "open"
        self._value = self.sv["open_value"]
        self._lock = threading.Lock()

    # ---------- state ----------
    def state(self) -> str:
        if self.moving:
            return "moving"
        reed = self.hw.reed_closed()
        if reed:
            return "closed"
        if not self.use_angle:
            if reed is False and self.commanded == "closed":
                return "unknown"  # told to fold but the magnet is not on the reed: jammed / half way
            return self.commanded
        ang = self.mpu.angle if self.mpu.ok else None
        if ang is not None:
            if abs(ang - self.c["closed_deg"]) <= self.c["verify_tolerance_deg"]:
                return "closed" if reed is None else "unknown"
            if abs(ang - self.c["open_deg"]) <= self.c["verify_tolerance_deg"]:
                return "open"
        if reed is False and ang is None:
            return "open" if self.commanded == "open" else "unknown"
        return self.commanded if not self.hw.servo else "unknown"

    # ---------- servo ----------
    def _set_servo(self, value: float):
        self._value = value
        if self.hw.servo is not None:
            self.hw.servo.value = max(-1.0, min(1.0, value))
        if self.mpu.mock:
            span = self.sv["open_value"] - self.sv["closed_value"]
            frac = (value - self.sv["closed_value"]) / span if span else 1
            self.mpu.mock_target = self.c["closed_deg"] + frac * (self.c["open_deg"] - self.c["closed_deg"])
        if self.hw.mock and self.hw.reed is not None:
            self.hw._mock_closed = abs(value - self.sv["closed_value"]) < 1e-6

    def _move(self, target_value: float, target_deg: float, watch_stall: bool) -> str:
        """Returns 'done' or 'blocked'."""
        # update once per servo frame (20 ms): many tiny moves read as one smooth motion, while
        # 100 ms steps make the servo visibly stutter. "steps" is only a lower bound now.
        steps = max(1, int(self.sv["steps"]), int(self.sv["move_sec"] / 0.02))
        start = self._value
        dt = self.sv["move_sec"] / steps
        history: list[tuple[float, float]] = []
        for i in range(1, steps + 1):
            self._set_servo(start + (target_value - start) * i / steps)
            t_end = time.time() + dt
            while time.time() < t_end:
                if watch_stall and self.use_angle and self.mpu.ok and self.mpu.angle is not None:
                    now = time.time()
                    history.append((now, self.mpu.angle))
                    history = [h for h in history if now - h[0] <= self.c["stall_window_sec"]]
                    far = abs(self.mpu.angle - target_deg) > self.c["verify_tolerance_deg"]
                    span = now - history[0][0]
                    if far and span >= self.c["stall_window_sec"] * 0.9 and i > 2:
                        change = abs(history[-1][1] - history[0][1])
                        if change < self.c["stall_min_change_deg"]:
                            return "blocked"
                time.sleep(max(0.0, min(0.05, t_end - time.time())))
        # let the panel settle
        time.sleep(0.5)
        return "done"

    # ---------- public actions ----------
    def open(self, cmd: dict | None = None) -> dict:
        with self._lock:
            if self.hw.servo is None:
                self.commanded = "open"
                return self._ack(cmd, "open", False, {"error": "servo_disabled", "state": self.state()})
            self.moving = True
            try:
                self._move(self.sv["open_value"], self.c["open_deg"], watch_stall=False)
            finally:
                self.moving = False
                if self.hw.servo is not None and hasattr(self.hw.servo, "detach"):
                    self.hw.servo.detach()  # stop jitter
            self.commanded = "open"
            if self.use_angle:
                self.mpu.reset_gust()  # vibration from the move would read as a gust
            return self._ack(cmd, "open", True, {"final_angle": self.mpu.angle if self.use_angle else None,
                                                 "state": self.state()})

    def safe_close(self, cmd: dict | None = None, reason: str = "") -> dict:
        with self._lock:
            log.info("safe_close (%s)", reason or (cmd or {}).get("reason"))
            # 1) WARN
            # flash for the warning only, then go back to the level the backend asked for
            # (otherwise the LED kept fast-blinking "danger" long after a manual fold)
            prev = self.led.level
            self.led.set("danger")
            beep(self.hw, self.c["warn_sec"], "warn")
            self.led.set(prev or "safe")
            if self.hw.servo is None:
                self.commanded = "closed"
                return self._ack(cmd, "safe_close", False, {"error": "servo_disabled", "state": self.state()})
            # 2) MOVE
            self.moving = True
            try:
                result = self._move(self.sv["closed_value"], self.c["closed_deg"], watch_stall=True)
                if result == "blocked":
                    log.warning("cover blocked at %.1f deg -> reopening", self.mpu.angle or -1)
                    blocked_at = self.mpu.angle
                    self._move(self.sv["open_value"], self.c["open_deg"], watch_stall=False)
                    self.commanded = "open"
                    self.emit_event("cover_blocked", {"angle": blocked_at, "target": self.c["closed_deg"]})
                    beep(self.hw, 1.5, "long")
                    self.led.refresh()
                    return self._ack(cmd, "safe_close", False, {"error": "blocked", "angle": blocked_at})
            finally:
                self.moving = False
                if self.hw.servo is not None and hasattr(self.hw.servo, "detach"):
                    self.hw.servo.detach()
            # 3) VERIFY
            reed = self.hw.reed_closed()
            if not self.use_angle and reed is False:  # give the rack a moment to swing onto the reed
                t_end = time.time() + float(self.c.get("verify_wait_sec", 2.0))
                while reed is False and time.time() < t_end:
                    time.sleep(0.1)
                    reed = self.hw.reed_closed()
            ang = self.mpu.angle if (self.use_angle and self.mpu.ok) else None
            angle_ok = ang is None or abs(ang - self.c["closed_deg"]) <= self.c["verify_tolerance_deg"]
            reed_ok = reed is None or reed
            self.commanded = "closed"
            detail = {"final_angle": ang, "reed_closed": reed}
            if angle_ok and reed_ok:
                return self._ack(cmd, "safe_close", True, detail)
            self.emit_event("cover_jammed", detail)
            beep(self.hw, 1.5, "long")
            self.led.refresh()
            return self._ack(cmd, "safe_close", False, {**detail, "error": "not_verified"})

    def _ack(self, cmd, action, success, detail):
        ack = {"cmd_id": (cmd or {}).get("cmd_id"), "target": "cover", "action": action,
               "success": success, "detail": detail, "ts": time.time()}
        if cmd is not None:
            self.emit_ack(ack)
        return ack
