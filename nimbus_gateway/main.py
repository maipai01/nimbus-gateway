"""Nimbus Gateway (Raspberry Pi 5) — entry point.

Publishes:  nimbus/node/{node}/telemetry, nimbus/gateway/{gw}/sensors|status|event|ack
Subscribes: nimbus/gateway/{gw}/actuator
"""
import json
import logging
import queue
import socket
import threading
import time

import paho.mqtt.client as mqtt

from . import config as config_mod
from . import discovery
from .ble import BleNodes
from .camera import Camera
from .cover import CoverController
from .hardware import Hardware, LedIndicator, beep
from .mpu6050 import MPU6050

VERSION = "2.0.0"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("gateway")


def local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return ""


class Gateway:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.gw = cfg["gateway_id"]
        self.t = lambda name: f"nimbus/gateway/{self.gw}/{name}"
        self.connected = False
        self.disconnected_since = time.time()
        self.wet_since: float | None = None
        self._was_wet: bool | None = None
        self.offline_closed = False
        self.commands: "queue.Queue[dict]" = queue.Queue()
        self._discovering = False
        self._last_discovery = 0.0

        self.hw = Hardware(cfg)
        self.mpu = MPU6050(cfg, mock=self.hw.mock)
        self.led = LedIndicator(self.hw)
        self.cover = CoverController(cfg, self.hw, self.mpu, self.led, self.event, self.ack)
        self.camera = Camera(cfg)
        self.ble = BleNodes(cfg, self.on_node_data)

        m = cfg["mqtt"]
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"nimbus-gw-{self.gw}")
        if m["username"]:
            self.client.username_pw_set(m["username"], m["password"])
        self.client.will_set(self.t("status"), json.dumps({"online": False, "ts": time.time()}), qos=1, retain=True)
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message
        self.client.reconnect_delay_set(1, 15)

    # ---------- MQTT ----------
    def pub(self, topic: str, payload: dict, retain=False):
        self.client.publish(topic, json.dumps(payload), qos=1, retain=retain)

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            log.error("MQTT connect refused: %s", reason_code)
            return
        self.connected = True
        log.info("MQTT connected as gateway %s", self.gw)
        client.subscribe(self.t("actuator"), qos=1)
        self.pub(self.t("status"), {"online": True, "ts": time.time(), "ip": local_ip(), "version": VERSION},
                 retain=True)
        if self.offline_closed:
            self.event("offline_close", {"note": "closed while backend was unreachable"})
            self.offline_closed = False

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        if self.connected:
            log.warning("MQTT disconnected: %s", reason_code)
        self.connected = False
        self.disconnected_since = time.time()

    def on_message(self, client, userdata, msg):
        try:
            self.commands.put(json.loads(msg.payload))
        except ValueError:
            log.warning("bad actuator JSON: %s", msg.payload[:100])

    def event(self, etype: str, detail: dict | None = None):
        log.info("event %s %s", etype, detail or "")
        self.pub(self.t("event"), {"ts": time.time(), "type": etype, "detail": detail or {}})

    def ack(self, ack: dict):
        self.pub(self.t("ack"), ack)

    # ---------- inputs ----------
    def on_node_data(self, node_id: str, metrics: dict):
        self.pub(f"nimbus/node/{node_id}/telemetry",
                 {"gateway_id": self.gw, "node_id": node_id, "ts": time.time(), "metrics": metrics})

    def read_sensors(self) -> dict:
        wet = self.hw.is_wet()
        reed = self.hw.reed_closed()
        state = self.cover.state()
        metrics = {}
        if wet is not None:
            metrics["rain"] = 1 if wet else 0
            if wet and self._was_wet is False and self.camera is not None:
                # rain just started: take a sky photo now (not in up to 90 s) so the ML/AI can confirm it
                log.info("rain detected -> capturing a sky photo")
                self.camera.request_capture()
            self._was_wet = wet
        if reed is not None:
            metrics["cover_closed"] = 1 if reed else 0
        if self.mpu.ok and self.mpu.wind_vane:
            # vane hangs on its own in the wind: always meaningful (servo vibration aside)
            tilt, g = self.mpu.wind_tilt(), self.mpu.gust_index()
            if tilt is not None:
                metrics["wind_tilt_deg"] = tilt
            if g is not None and state != "moving":
                metrics["gust_index"] = g
        elif self.mpu.ok and self.mpu.angle is not None:
            metrics["cover_angle_deg"] = round(self.mpu.angle, 1)
            if state == "open":
                g = self.mpu.gust_index()
                if g is not None:
                    metrics["gust_index"] = g
        return {"ts": time.time(), "metrics": metrics, "state": {"cover": state}}

    def setup_button(self):
        b = self.hw.button
        if b is None or self.hw.mock:
            return
        held = {"v": False}

        def pressed():
            held["v"] = False

        def on_held():
            held["v"] = True
            self.event("laundry_stop", {"by": "button"})
            beep(self.hw, 0.8, "long")
            self.led.refresh()

        def toggle_rack():
            # short press = fold / unfold the rack by hand. Unfolding also starts the drying timer.
            folded = self.cover.commanded == "closed" or self.hw.reed_closed()
            if folded:
                self.event("laundry_start", {"by": "button"})
                self.cover.open({"cmd_id": None, "reason": "button"})
            else:
                self.cover.safe_close({"cmd_id": None, "reason": "button"}, "button")

        def released():
            if not held["v"]:
                if self.cover.moving:
                    return
                threading.Thread(target=toggle_rack, daemon=True).start()

        b.when_pressed = pressed
        b.when_held = on_held
        b.when_released = released

    # ---------- commands ----------
    def handle(self, cmd: dict):
        target, action = cmd.get("target"), cmd.get("action")
        log.info("command %s/%s (%s)", target, action, cmd.get("reason", ""))
        if target == "cover":
            if action == "safe_close":
                self.cover.safe_close(cmd, cmd.get("reason", ""))
            elif action == "open":
                self.cover.open(cmd)
            else:
                self.ack({**cmd, "success": False, "detail": {"error": "unknown action"}, "ts": time.time()})
            return
        ok = True
        if target == "led":
            self.led.set(action)
        elif target == "buzzer":
            beep(self.hw, 1.5 if action == "long" else 0.6, "long" if action == "long" else "warn")
            self.led.refresh()
        elif target == "camera":
            self.camera.request_capture()
        else:
            ok = False
        self.ack({"cmd_id": cmd.get("cmd_id"), "target": target, "action": action, "success": ok,
                  "detail": {}, "ts": time.time()})

    def command_loop(self):
        while True:
            cmd = self.commands.get()
            try:
                self.handle(cmd)
            except Exception:
                log.exception("command failed: %s", cmd)

    # ---------- main loop ----------
    def offline_fallback(self, wet: bool | None):
        """Rain + no broker for > N seconds -> close by ourselves (blueprint 4.4)."""
        now = time.time()
        self.wet_since = (self.wet_since or now) if wet else None
        limit = self.cfg["cover"]["offline_close_after_sec"]
        if (wet and not self.connected and now - self.disconnected_since > limit
                and now - (self.wet_since or now) > 5 and self.cover.state() not in ("closed", "moving")):
            log.warning("OFFLINE FALLBACK: raining and backend unreachable for %.0fs -> safe_close",
                        now - self.disconnected_since)
            self.cover.safe_close(None, "offline_fallback")
            self.offline_closed = True

    def maybe_rediscover(self):
        """Broker unreachable for a while -> look for the Nimbus server on the current network."""
        d = self.cfg["discovery"]
        if (not d["enabled"] or self.connected or self._discovering
                or time.time() - self.disconnected_since < d["after_sec"]
                or time.time() - self._last_discovery < d["after_sec"]):
            return
        self._discovering = True
        self._last_discovery = time.time()

        def work():
            try:
                m = self.cfg["mqtt"]
                host = discovery.find_server([m["host"], *d.get("candidates", [])], m["port"], 8000)
                if host and host != m["host"]:
                    log.info("found Nimbus server at %s (was %s) -> switching", host, m["host"])
                    m["host"] = host
                    self.cfg["backend"]["url"] = f"http://{host}:8000"
                    config_mod.save_cover_calibration(self.cfg, **{"mqtt.host": host,
                                                                   "backend.url": f"http://{host}:8000"})
                    self.client.disconnect()
                    self.client.connect_async(host, m["port"], keepalive=20)
                elif not host:
                    log.warning("no Nimbus server found on this network yet")
            except Exception:
                log.exception("discovery failed")
            finally:
                self._discovering = False

        threading.Thread(target=work, daemon=True, name="discovery").start()

    def run(self):
        m = self.cfg["mqtt"]
        log.info("Nimbus gateway %s v%s (mock=%s) -> mqtt %s:%s, backend %s", self.gw, VERSION, self.hw.mock,
                 m["host"], m["port"], self.cfg["backend"]["url"])
        self.client.connect_async(m["host"], m["port"], keepalive=20)
        self.client.loop_start()
        self.mpu.start()
        self.setup_button()
        self.camera.start()
        self.ble.start()
        threading.Thread(target=self.command_loop, daemon=True, name="commands").start()
        self.led.set("safe")
        interval = self.cfg["sensors"]["interval_sec"]
        while True:
            t0 = time.time()
            try:
                data = self.read_sensors()
                if self.connected:
                    self.pub(self.t("sensors"), data)
                self.offline_fallback(data["metrics"].get("rain") == 1)
                self.maybe_rediscover()
            except Exception:
                log.exception("sensor loop error")
            time.sleep(max(0.2, interval - (time.time() - t0)))


def main():
    Gateway(config_mod.load()).run()


if __name__ == "__main__":
    main()
