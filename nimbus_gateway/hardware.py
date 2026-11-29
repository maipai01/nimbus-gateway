"""GPIO devices for Raspberry Pi 5 (gpiozero + lgpio). Falls back to fakes when mock=True or no GPIO."""
import logging
import os
import random
import time
from pathlib import Path

log = logging.getLogger("hw")


class _FakeInput:
    def __init__(self, value_fn):
        self._fn = value_fn
        self.when_pressed = None
        self.when_released = None
        self.when_held = None

    @property
    def is_active(self):
        return bool(self._fn())


class _FakeOutput:
    def __init__(self, name):
        self.name = name
        self.state = "off"

    def on(self):
        self.state = "on"

    def off(self):
        self.state = "off"

    def blink(self, on_time=0.5, off_time=0.5, n=None, background=True):
        self.state = f"blink {on_time}/{off_time}"

    def beep(self, on_time=0.2, off_time=0.2, n=None, background=True):
        self.state = f"beep x{n}"


class _FakeServo:
    def __init__(self):
        self.value = 0.0

    def detach(self):
        pass


MOCK_RAIN_FILE = Path(os.environ.get("NIMBUS_MOCK_RAIN_FILE", "mock_rain"))


class Hardware:
    """Owns every GPIO device. Attributes may be None when a part is not configured."""

    def __init__(self, cfg: dict):
        self.mock = cfg["mock"]
        s = cfg["sensors"]
        self.rain = self.reed = self.button = None
        self.red = self.green = self.blue = self.buzzer = self.servo = None
        if not self.mock:
            try:
                import gpiozero  # noqa: F401
            except ImportError:
                log.warning("gpiozero not available -> mock hardware")
                self.mock = True
        if self.mock:
            self._init_mock(cfg)
        else:
            self._init_real(cfg)
        self.rain_active_low = s["rain_active_low"]

    # ---------- real ----------
    def _init_real(self, cfg):
        from gpiozero import LED, Button, Buzzer, DigitalInputDevice, Servo
        s, b = cfg["sensors"], cfg["button"]
        # Raindrop DO pulls to GND when wet -> internal pull-up, is_active = LOW = wet
        self.rain = DigitalInputDevice(s["rain_pin"], pull_up=True)
        # Reed modules differ: some pull S LOW when the magnet is near, others drive it HIGH.
        # is_active always means "roof closed (magnet near)".
        self.reed = DigitalInputDevice(s["reed_pin"], pull_up=bool(s["reed_closed_low"]))
        if b["active"] == "high":
            self.button = Button(b["pin"], pull_up=False, hold_time=b["hold_sec"], bounce_time=0.05)
        else:
            self.button = Button(b["pin"], pull_up=True, hold_time=b["hold_sec"], bounce_time=0.05)
        led = cfg["led"]
        self.red = LED(led["red_pin"]) if led.get("red_pin") is not None else None
        self.green = LED(led["green_pin"]) if led.get("green_pin") is not None else None
        self.blue = LED(led["blue_pin"]) if led.get("blue_pin") is not None else None
        if cfg["buzzer"].get("pin") is not None:
            self.buzzer = Buzzer(cfg["buzzer"]["pin"])
        sv = cfg["servo"]
        if sv["enabled"]:
            self.servo = Servo(sv["pin"], min_pulse_width=sv["min_pulse_ms"] / 1000,
                               max_pulse_width=sv["max_pulse_ms"] / 1000, initial_value=None)
        log.info("GPIO ready: rain=%s reed=%s button=%s led=%s servo=%s", s["rain_pin"], s["reed_pin"], b["pin"],
                 led, sv["pin"] if sv["enabled"] else "disabled")

    # ---------- mock ----------
    def _init_mock(self, cfg):
        self.rain = _FakeInput(lambda: MOCK_RAIN_FILE.exists())  # create file "mock_rain" to simulate rain
        self._mock_closed = False
        self.reed = _FakeInput(lambda: self._mock_closed)
        self.button = _FakeInput(lambda: False)
        self.red = _FakeOutput("red")
        self.buzzer = _FakeOutput("buzzer")
        self.servo = _FakeServo() if cfg["servo"]["enabled"] else None
        log.info("MOCK hardware (create ./mock_rain to simulate rain)")

    # ---------- readings ----------
    def is_wet(self) -> bool | None:
        if self.rain is None:
            return None
        active = self.rain.is_active  # LOW on the pin
        return active if self.rain_active_low else not active

    def reed_closed(self) -> bool | None:
        return None if self.reed is None else bool(self.reed.is_active)


class LedIndicator:
    """Renders a status level with whatever LEDs exist.
    RGB: safe=green, warn=yellow, danger=red blinking, manual=blue.
    Single red LED: safe=off, warn=slow blink, danger=fast blink, manual=short blip."""

    def __init__(self, hw: Hardware):
        self.hw = hw
        self.level = None

    def _all_off(self):
        for led in (self.hw.red, self.hw.green, self.hw.blue):
            if led:
                led.off()

    def set(self, level: str):
        if level == self.level:
            return
        self.level = level
        hw = self.hw
        self._all_off()
        rgb = hw.green is not None
        if level == "safe":
            if rgb:
                hw.green.on()
        elif level == "warn":
            if rgb:
                hw.red.on()
                hw.green.on()
            elif hw.red:
                hw.red.blink(on_time=0.8, off_time=0.8)
        elif level == "danger":
            if hw.red:
                hw.red.blink(on_time=0.15, off_time=0.15)
        elif level == "manual":
            if hw.blue:
                hw.blue.on()
            elif hw.red:
                hw.red.blink(on_time=0.05, off_time=2.0)
        log.info("LED -> %s", level)

    def refresh(self):
        """Re-apply the current level (e.g. after the LED was borrowed for a buzzer-less warning)."""
        level, self.level = self.level, None
        if level:
            self.set(level)


def beep(hw: Hardware, seconds: float, pattern: str = "warn"):
    """Buzzer if present; otherwise flash the red LED so the warning is still visible."""
    dev = hw.buzzer or hw.red
    if dev is None:
        time.sleep(seconds)
        return
    if pattern == "long":
        dev.on()
        time.sleep(seconds)
        dev.off()
    else:
        n = max(1, int(seconds / 0.4))
        if hasattr(dev, "beep"):
            dev.beep(on_time=0.2, off_time=0.2, n=n, background=False)
        else:
            dev.blink(on_time=0.2, off_time=0.2, n=n, background=False)


def mock_value(base: float, spread: float) -> float:
    return round(base + random.uniform(-spread, spread), 2)
