"""Loads config.yaml + secrets from .env / environment variables."""
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "gateway_id": "",
    "mock": False,
    "mqtt": {"host": "192.168.137.1", "port": 1883, "username": "nimbus", "password": ""},
    "backend": {"url": "http://192.168.137.1:8000", "api_key": ""},
    # if the broker is unreachable for after_sec, scan the local network for the Nimbus server
    "discovery": {"enabled": True, "after_sec": 30, "candidates": ["192.168.137.1"]},
    "sensors": {"interval_sec": 3, "rain_pin": 27, "rain_active_low": True,
                "reed_pin": 24, "reed_closed_low": False},
    "button": {"pin": 22, "active": "high", "hold_sec": 3},
    "mpu6050": {"enabled": True, "bus": 1, "address": 0x68, "axis": "pitch", "sample_hz": 50,
                "gust_baseline_rms": 0.02, "mount": "roof", "rest_vector": None, "vane_baseline_deg": 1.0},
    "cover": {"type": "roof", "verify_wait_sec": 2.0, "open_deg": 80.0, "closed_deg": 0.0, "verify_tolerance_deg": 10.0,
              "stall_window_sec": 0.5, "stall_min_change_deg": 1.0, "warn_sec": 3.0,
              "offline_close_after_sec": 60},
    "servo": {"enabled": False, "pin": 18, "open_value": 1.0, "closed_value": -1.0,
              "min_pulse_ms": 0.5, "max_pulse_ms": 2.5, "move_sec": 2.0, "steps": 20},
    "led": {"red_pin": 5, "green_pin": None, "blue_pin": None},
    "buzzer": {"pin": None},
    "camera": {"enabled": True, "width": 1280, "height": 720, "upload_interval_sec": 90},
    "ble": {"enabled": True, "service_uuid": "4fafc201-1fb5-459e-8fcc-c5c9c331914b",
            "sensor_char_uuid": "beb5483e-36e1-4688-b7f5-ea07361b26a8", "scan_interval_sec": 10,
            "connect_timeout_sec": 45, "mode": "advertising"},
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def _load_dotenv(path: Path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def _mac_id() -> str:
    for iface in ("eth0", "wlan0"):
        p = Path(f"/sys/class/net/{iface}/address")
        if p.exists():
            return p.read_text().strip().replace(":", "")
    import uuid
    return f"{uuid.getnode():012x}"


def load(path: str | None = None) -> dict:
    _load_dotenv(ROOT / ".env")
    cfg_path = Path(path or os.environ.get("NIMBUS_CONFIG", ROOT / "config.yaml"))
    user = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    cfg = _merge(DEFAULTS, user or {})
    cfg["_path"] = str(cfg_path)
    cfg["mqtt"]["password"] = os.environ.get("MQTT_PASSWORD", cfg["mqtt"]["password"])
    cfg["mqtt"]["username"] = os.environ.get("MQTT_USERNAME", cfg["mqtt"]["username"])
    cfg["backend"]["api_key"] = os.environ.get("DEVICE_API_KEY", cfg["backend"]["api_key"])
    if os.environ.get("NIMBUS_MOCK") == "1":
        cfg["mock"] = True
    cfg["gateway_id"] = cfg["gateway_id"] or _mac_id()
    return cfg


def save_cover_calibration(cfg: dict, **values):
    """Persist calibrated values (open/closed angle, gust baseline) back into config.yaml."""
    p = Path(cfg["_path"])
    data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    data = data or {}
    for dotted, v in values.items():
        section, key = dotted.split(".")
        data.setdefault(section, {})[key] = v
    p.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
