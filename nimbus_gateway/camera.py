"""Pi Camera Module 3 via picamera2: periodic + on-demand photo upload to the backend (HTTP POST)."""
import io
import logging
import threading
import time

import requests

log = logging.getLogger("camera")


class Camera:
    def __init__(self, cfg: dict):
        c = cfg["camera"]
        self.enabled = c["enabled"]
        self.size = (c["width"], c["height"])
        self.interval = c["upload_interval_sec"]
        self._backend_cfg = cfg["backend"]  # read on every upload: discovery may change the URL
        self.api_key = cfg["backend"]["api_key"]
        self.gateway_id = cfg["gateway_id"]
        self.mock = cfg["mock"]
        self.cam = None
        self.last_upload: float = 0
        self.last_error: str | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        if not self.enabled:
            return
        if self.mock:
            log.info("MOCK camera (synthetic sky image)")
            return
        try:
            from picamera2 import Picamera2
            self.cam = Picamera2()
            self.cam.configure(self.cam.create_still_configuration(main={"size": self.size}))
            self.cam.start()
            time.sleep(1.5)  # auto-exposure settle
            log.info("camera ready %sx%s", *self.size)
        except Exception as e:
            log.error("camera init failed: %s", e)
            self.enabled = False

    @property
    def backend(self) -> str:
        return self._backend_cfg["url"].rstrip("/")

    def capture_jpeg(self) -> bytes:
        with self._lock:
            if self.mock:
                return _synthetic_jpeg(self.size)
            buf = io.BytesIO()
            self.cam.capture_file(buf, format="jpeg")
            return buf.getvalue()

    def upload(self) -> dict | None:
        try:
            data = self.capture_jpeg()
            r = requests.post(f"{self.backend}/api/images/upload", headers={"X-Api-Key": self.api_key},
                              data={"gateway_id": self.gateway_id},
                              files={"file": ("photo.jpg", data, "image/jpeg")}, timeout=20)
            r.raise_for_status()
            self.last_upload = time.time()
            self.last_error = None
            res = r.json()
            log.info("uploaded photo (%d KB) -> image %s", len(data) // 1024, res.get("image_id"))
            return res
        except Exception as e:
            self.last_error = str(e)
            log.warning("photo upload failed: %s", e)
            return None

    def request_capture(self):
        self._wake.set()

    def _loop(self):
        while True:
            self.upload()
            self._wake.wait(self.interval)
            self._wake.clear()

    def start(self):
        if self.enabled:
            threading.Thread(target=self._loop, daemon=True, name="camera").start()


def _synthetic_jpeg(size) -> bytes:
    from PIL import Image, ImageDraw
    w, h = size
    shade = int(80 + 120 * ((time.time() / 60) % 1))
    img = Image.new("RGB", (w, h), (shade, shade + 20, min(255, shade + 80)))
    d = ImageDraw.Draw(img)
    d.ellipse((w * 0.2, h * 0.1, w * 0.6, h * 0.35), fill=(110, 110, 115))
    d.rectangle((0, h // 2, w, h), fill=(70, 60, 50))
    d.line((0, int(h * 0.62), w, int(h * 0.62)), fill=(200, 200, 200), width=4)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()
