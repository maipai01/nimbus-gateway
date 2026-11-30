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


ADV_COMPANY_ID = 0xFFFF  # "reserved for testing"; payload starts with b"N" + version


def parse_adv(payload: bytes) -> tuple[int, dict] | None:
    """Sensor-node manufacturer data -> (seq, raw dict in the same keys as the GATT JSON).
    Layout (little endian, after the company id): 'N' ver seq | temp i16 x100 | hum u16 x100 |
    pres u16 hPa x10 | lux u24 x10 | tempDHT i16 x100 | humDHT u16 x100. Missing = 0x8000 / all 0xFF."""
    if len(payload) < 16 or payload[0:1] != b"N" or payload[1] != 1:
        return None
    seq = payload[2]

    def i16(o, k):
        v = int.from_bytes(payload[o:o + 2], "little", signed=True)
        return None if v == -32768 else v / k

    def u(o, n, k):
        v = int.from_bytes(payload[o:o + n], "little")
        return None if v == (1 << 8 * n) - 1 else v / k

    return seq, {"temp": i16(3, 100), "hum": u(5, 2, 100), "pres": u(7, 2, 10), "lux": u(9, 3, 10),
                 "tempDHT": i16(12, 100), "humDHT": u(14, 2, 100)}


class BleNodes:
    def __init__(self, cfg: dict, on_data):
        c = cfg["ble"]
        self.enabled = c["enabled"] and not cfg["mock"]
        self.mock = cfg["mock"]
        self.service = c["service_uuid"].lower()
        self.char = c["sensor_char_uuid"]
        self.scan_interval = c["scan_interval_sec"]
        self.connect_timeout = c.get("connect_timeout_sec", 45)
        # "advertising": read readings from the node's advertisements (no connection; robust)
        # "connect": connect + subscribe to the notify characteristic (old firmware)
        self.mode = c.get("mode", "advertising")
        self.on_data = on_data
        self.connected: dict[str, float] = {}  # node_id -> last data time
        self.connecting = 0  # sessions still in the LE connect phase (scan is paused meanwhile)

    def start(self):
        if self.mock:
            threading.Thread(target=self._mock_loop, daemon=True, name="ble-mock").start()
        elif self.enabled:
            main = self._adv_main if self.mode == "advertising" else self._main
            threading.Thread(target=lambda: asyncio.run(main()), daemon=True, name="ble").start()

    async def _adv_main(self):
        from bleak import BleakScanner
        last_seq: dict[str, int] = {}

        def on_adv(dev, adv):
            payload = (adv.manufacturer_data or {}).get(ADV_COMPANY_ID)
            parsed = parse_adv(payload) if payload else None
            if not parsed:
                return
            seq, raw = parsed
            node_id = dev.address.replace(":", "").lower()
            if last_seq.get(node_id) == seq:  # the same reading is advertised many times
                return
            if node_id not in last_seq:
                log.info("receiving advertised data from sensor node %s (rssi %s)", node_id, adv.rssi)
            last_seq[node_id] = seq
            metrics = normalize(raw)
            if metrics:
                self.connected[node_id] = time.time()
                self.on_data(node_id, metrics)

        while True:
            try:
                async with BleakScanner(detection_callback=on_adv):
                    log.info("BLE: listening for sensor-node advertisements")
                    while True:
                        await asyncio.sleep(30)
                        for n, t in list(self.connected.items()):
                            if time.time() - t > 60:
                                log.warning("no advertisement from sensor node %s for 60 s", n)
                                self.connected.pop(n, None)
                                last_seq.pop(n, None)
            except Exception as e:
                log.warning("BLE scanner error: %r (restarting in 5 s)", e)
                await asyncio.sleep(5)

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
            if self.connecting:  # scanning during an LE connect makes BlueZ abort it
                await asyncio.sleep(1)
                continue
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
                if node_id not in self.connected:
                    log.info("receiving data from %s", node_id)
                self.connected[node_id] = time.time()
                self.on_data(node_id, metrics)

        t0 = time.time()
        stage = "connect"
        self.connecting += 1
        try:
            client = BleakClient(dev, timeout=self.connect_timeout)
            try:
                await client.connect()
            finally:
                self.connecting -= 1
            try:
                stage = "subscribe"
                await client.start_notify(self.char, handler)
                log.info("subscribed to %s (connected in %.1f s)", node_id, time.time() - t0)
                stage = "session"
                while client.is_connected:
                    await asyncio.sleep(2)
            finally:
                await client.disconnect()
            log.warning("BLE session %s ended: disconnected", node_id)
        except Exception as e:
            log.warning("BLE %s failed at %s after %.1f s: %r", node_id, stage, time.time() - t0, e)
        finally:
            self.connected.pop(node_id, None)
            # A timed-out connect can leave BlueZ holding a half-open link; the ESP32 accepts only one
            # central, so every later attempt would fail. Drop it explicitly.
            await _bluez_disconnect(dev.address)


async def _bluez_disconnect(addr: str):
    try:
        p = await asyncio.create_subprocess_exec("bluetoothctl", "disconnect", addr,
                                                 stdout=asyncio.subprocess.DEVNULL,
                                                 stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(p.wait(), 10)
    except Exception as e:
        log.debug("bluetoothctl disconnect %s failed: %s", addr, e)
