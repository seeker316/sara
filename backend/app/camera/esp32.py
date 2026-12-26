"""Client for the SARA ESP32-CAM firmware (home-app/camera/sara_cam).

    GET  /capture         a fresh 1600x1200 JPEG
    GET  /status          signal, uptime, light, firmware version
    POST /light?on=1|0    the bright LED (it switches itself off after a minute)
    GET  :81/stream       multipart JPEG video; ?size=svga (800x600) suits barcodes

Every request sends the camera's key as X-Sara-Token. Settings: SARA_CAMERA_URL
(e.g. http://192.168.1.50) and SARA_CAMERA_TOKEN (CAMERA_TOKEN from the camera's secrets.h).
"""

import time
from collections.abc import Iterator
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.config import get_secret, get_settings


class CameraError(RuntimeError):
    """The camera is unreachable or answered badly."""


class CameraNotConfigured(CameraError):
    pass


class Esp32Camera:
    def __init__(self, base_url: str, token: str, stream_port: int = 81,
                 http_client: Optional[httpx.Client] = None, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        parts = urlsplit(self.base_url)
        self.stream_url = urlunsplit(parts._replace(netloc=f"{parts.hostname}:{stream_port}"))
        self.headers = {"X-Sara-Token": token}
        self.http = http_client or httpx.Client(timeout=timeout)

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            response = self.http.request(method, url, headers=self.headers, **kwargs)
        except httpx.HTTPError as exc:
            raise CameraError(f"Can't reach the camera: {exc}") from exc
        if response.status_code == 401:
            raise CameraError("The camera refused its key (check SARA_CAMERA_TOKEN)")
        if response.status_code >= 400:
            raise CameraError(f"The camera answered {response.status_code}: {response.text[:200]}")
        return response

    def status(self) -> dict:
        try:
            return self._request("GET", f"{self.base_url}/status").json()
        except ValueError as exc:
            raise CameraError("The camera's status isn't JSON") from exc

    def set_light(self, on: bool) -> bool:
        return self._request("POST", f"{self.base_url}/light", params={"on": int(on)}).text.strip() == "on"

    def capture(self, light: bool = False, settle_s: float = 0.4) -> bytes:
        """A fresh photo. With light=True the LED is switched on for the shot and off afterwards."""
        if light:
            self.set_light(True)
            time.sleep(settle_s)
        try:
            response = self._request("GET", f"{self.base_url}/capture")
        finally:
            if light:
                try:
                    self.set_light(False)
                except CameraError:
                    pass  # it switches itself off after a minute anyway
        data = response.content
        expected = response.headers.get("Content-Length")
        if (expected and int(expected) != len(data)) or not data.startswith(b"\xff\xd8"):
            raise CameraError("The photo arrived incomplete; try again")
        return data

    def stream(self, size: str = "svga") -> Iterator[bytes]:
        """Raw multipart bytes of the live stream, for passing through to a screen."""
        try:
            with self.http.stream("GET", f"{self.stream_url}/stream", params={"size": size},
                                  headers=self.headers, timeout=httpx.Timeout(10.0, read=15.0)) as response:
                if response.status_code != 200:
                    raise CameraError(f"The camera's stream answered {response.status_code}")
                yield from response.iter_bytes()
        except httpx.HTTPError as exc:
            raise CameraError(f"The camera's stream stopped: {exc}") from exc

    def frames(self, size: str = "svga") -> Iterator[bytes]:
        """The JPEG frames of the live stream, one by one."""
        buffer = b""
        for chunk in self.stream(size):
            buffer += chunk
            while True:
                head_end = buffer.find(b"\r\n\r\n")
                if head_end == -1:
                    break
                headers = buffer[:head_end].decode("latin-1").lower()
                length = next((int(line.split(":", 1)[1]) for line in headers.splitlines()
                               if line.startswith("content-length:")), None)
                if length is None:
                    buffer = buffer[head_end + 4:]  # not a frame header (e.g. a boundary line alone)
                    continue
                start = head_end + 4
                if len(buffer) < start + length:
                    break
                yield buffer[start:start + length]
                buffer = buffer[start + length:].lstrip(b"\r\n")
            if len(buffer) > 2_000_000:
                raise CameraError("The camera's stream doesn't look like video")


def get_camera() -> Esp32Camera:
    """The configured camera (FastAPI dependency; tests override it)."""
    settings = get_settings()
    token = get_secret("SARA_CAMERA_TOKEN")
    if not settings.camera_url or not token:
        raise CameraNotConfigured("No camera set up: set SARA_CAMERA_URL and SARA_CAMERA_TOKEN")
    return Esp32Camera(settings.camera_url, token, settings.camera_stream_port)
