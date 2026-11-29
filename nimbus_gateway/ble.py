"""BLE client for ESP32 Sensor Nodes (bleak). Compatible with the existing Nimbus-Sensor-Node firmware:
service 4fafc201-..., notify characteristic beb5483e-...-26a8 sending
{"temp":..,"pres":..,"hum":..,"lux":..,"tempDHT":..,"humDHT":..}
"""
import asyncio
import json
import logging
import threading
import time

log = logging.getLogger("ble")


def normalize(raw: dict) -> dict:
    """ESP32 JSON -> contract metric names. BME280 is the primary temp/humidity source."""
    m = {}

    def num(k):
        v = raw.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return None if v != v else v  # drop NaN

    if (v := num("temp")) is not None:
        m["temperature"] = round(v, 2)
    if (v := num("hum")) is not None:
        m["humidity"] = round(v, 2)
    if (v := num("pres")) is not None:
        m["pressure"] = round(v / 100 if v > 2000 else v, 2)  # Pa -> hPa if needed
    if (v := num("lux")) is not None:
        m["lux"] = round(v, 1)
    if (v := num("tempDHT")) is not None:
        m["dht22_temperature"] = round(v, 2)
    if (v := num("humDHT")) is not None:
        m["dht22_humidity"] = round(v, 2)
    if (v := num("light")) is not None:  # optional KY-018, relative 0-100 %
        m["light_pct"] = round(v, 1)
    return m


class BleNodes:
    def __init__(self, cfg: dict, on_data):
        c = cfg["ble"]
        self.enabled = c["enabled"] and not cfg["mock"]
        self.mock = cfg["mock"]
        self.service = c["service_uuid"].lower()
        self.char = c["sensor_char_uuid"]
        self.scan_interval = c["scan_interval_sec"]
        self.on_data = on_data
        self.connected: dict[str, float] = {}  # node_id -> last data time

    def start(self):
        if self.mock:
            threading.Thread(target=self._mock_loop, daemon=True, name="ble-mock").start()
        elif self.enabled:
            threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True, name="ble").start()

    def _mock_loop(self):
        import random
        node = "mock00e5p32"
        while True:
            raw = {"temp": 31 + random.uniform(-0.5, 0.5), "pres": 100720 + random.uniform(-30, 30),
                   "hum": 70 + random.uniform(-2, 2), "lux": 20000 + random.uniform(-500, 500),
                   "tempDHT": 31.4, "humDHT": 69}
            self.connected[node] = time.time()
            self.on_data(node, normalize(raw))
            time.sleep(5)

    async def _main(self):
        from bleak import BleakScanner
        tasks: dict[str, asyncio.Task] = {}
        while True:
            try:
                found = await BleakScanner.discover(timeout=5.0, return_adv=True)
                for addr, (dev, adv) in found.items():
                    uuids = [u.lower() for u in (adv.service_uuids or [])]
                    if self.service in uuids and (addr not in tasks or tasks[addr].done()):
                        log.info("found sensor node %s (%s)", dev.name, addr)
                        tasks[addr] = asyncio.create_task(self._session(dev))
            except Exception as e:
                log.warning("BLE scan error: %s", e)
            await asyncio.sleep(self.scan_interval)

    async def _session(self, dev):
        from bleak import BleakClient
        node_id = dev.address.replace(":", "").lower()

        def handler(_, data: bytearray):
            text = data.decode("utf-8", errors="ignore").strip()
            try:
                raw = json.loads(text)
            except ValueError:
                log.debug("non-JSON from %s: %s", node_id, text)
                return
            metrics = normalize(raw)
            if metrics:
                self.connected[node_id] = time.time()
                self.on_data(node_id, metrics)

        try:
            async with BleakClient(dev, timeout=15.0) as client:
                await client.start_notify(self.char, handler)
                log.info("subscribed to %s", node_id)
                while client.is_connected:
                    await asyncio.sleep(2)
        except Exception as e:
            log.warning("BLE session %s ended: %s", node_id, e)
        finally:
            self.connected.pop(node_id, None)
