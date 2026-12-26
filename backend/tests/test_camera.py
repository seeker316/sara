"""The ESP32-CAM client, the live barcode scan and the camera endpoints, against a fake camera."""

from io import BytesIO

import httpx
import pytest
from helpers import FakeSource, ScriptedProvider, ai_item, barcode_photo, use_fakes
from PIL import Image

from app.api.camera import camera_or_503
from app.barcode.lookup import ProductFacts
from app.camera.esp32 import CameraError, Esp32Camera
from app.camera.scan import scan_for_barcode

TOKEN = "cam-key"
CHINGS = "8901595862962"


def jpeg(*codes) -> bytes:
    out = BytesIO()
    Image.open(BytesIO(barcode_photo(*codes, size=(900, 600)))).convert("RGB").save(out, format="JPEG", quality=95)
    return out.getvalue()


def multipart(frames: list[bytes]) -> bytes:
    return b"".join(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n%s\r\n" % (len(f), f)
                    for f in frames)


class FakeCamera:
    """Answers like the sara_cam firmware."""

    def __init__(self, frames=(), photo=None):
        self.frames, self.photo = list(frames), photo or jpeg(CHINGS)
        self.calls, self.light = [], False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.port or 80} {request.url.path}")
        if request.headers.get("X-Sara-Token") != TOKEN:
            return httpx.Response(401, text="Wrong or missing token")
        path = request.url.path
        if path == "/status":
            return httpx.Response(200, json={"version": "5", "signal_dbm": -60, "uptime_s": 12, "light": self.light})
        if path == "/light":
            self.light = request.url.params["on"] == "1"
            return httpx.Response(200, text="on" if self.light else "off")
        if path == "/capture":
            return httpx.Response(200, content=self.photo, headers={"Content-Type": "image/jpeg"})
        if path == "/stream" and request.url.port == 81:
            data = multipart(self.frames)
            chunks = [data[i:i + 1000] for i in range(0, len(data), 1000)]  # awkward chunk borders
            return httpx.Response(200, content=iter(chunks))
        return httpx.Response(404)

    def client(self, token=TOKEN) -> Esp32Camera:
        return Esp32Camera("http://cam.local", token, http_client=httpx.Client(transport=httpx.MockTransport(self.handler)))


def test_status_light_and_photo():
    fake = FakeCamera()
    camera = fake.client()
    assert camera.status()["version"] == "5"
    assert camera.set_light(True) is True and camera.set_light(False) is False
    fake.calls.clear()
    assert camera.capture(light=True, settle_s=0) == fake.photo
    assert fake.calls == ["POST 80 /light", "GET 80 /capture", "POST 80 /light"] and fake.light is False


def test_camera_errors():
    with pytest.raises(CameraError, match="refused its key"):
        FakeCamera().client(token="wrong").status()
    with pytest.raises(CameraError, match="incomplete"):
        FakeCamera(photo=b"not a jpeg").client().capture()

    def down(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(CameraError, match="Can't reach"):
        Esp32Camera("http://cam.local", TOKEN, http_client=httpx.Client(transport=httpx.MockTransport(down))).status()


def test_frames_are_split_correctly():
    frames = [jpeg(), jpeg(CHINGS), b"\xff\xd8tiny\xff\xd9"]
    camera = FakeCamera(frames).client()
    assert list(camera.frames()) == frames
    assert camera.stream_url == "http://cam.local:81"


def test_scan_needs_two_agreeing_frames():
    found = scan_for_barcode(FakeCamera([jpeg(), jpeg(CHINGS), b"broken", jpeg(CHINGS)]).client())
    assert found is not None and found.code == CHINGS
    assert scan_for_barcode(FakeCamera([jpeg(CHINGS), jpeg(), jpeg()]).client()) is None


def test_scan_gives_up_after_timeout():
    ticks = iter(range(100))
    frames = [jpeg()] * 5 + [jpeg(CHINGS)] * 2
    assert scan_for_barcode(FakeCamera(frames).client(), timeout_s=3, clock=lambda: next(ticks)) is None


# ---------- API ----------

@pytest.fixture
def fake_camera(client):
    from app.main import app
    fake = FakeCamera(frames=[jpeg(CHINGS), jpeg(CHINGS)])
    provider = ScriptedProvider([ai_item("Chutney", "Ching's Secret")], kind="single_item")
    use_fakes(app, provider, [FakeSource({CHINGS: ProductFacts(name="Schezwan Chutney", brand="Ching's Secret")})])
    app.dependency_overrides[camera_or_503] = fake.client
    yield fake
    app.dependency_overrides.clear()


def test_camera_endpoints(client, fake_camera):
    assert client.get("/camera/status").json()["signal_dbm"] == -60
    assert client.post("/camera/light", json={"on": True}).json() == {"on": True}
    photo = client.get("/camera/photo")
    assert photo.status_code == 200 and photo.content == fake_camera.photo

    scanned = client.post("/camera/scan", params={"timeout": 5})
    assert scanned.status_code == 200, scanned.text
    assert scanned.json()["code"] == CHINGS and scanned.json()["info"]["brand"] == "Ching's Secret"

    stream = client.get("/camera/stream")
    assert stream.status_code == 200 and stream.headers["content-type"].startswith("multipart/x-mixed-replace")
    assert stream.content.startswith(b"--frame")


def test_camera_draft(client, fake_camera):
    response = client.post("/camera/draft", data={"light": "true", "hints": "top shelf"})
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["source"] == "camera" and draft["hints"] == "top shelf"
    assert draft["items"][0]["barcode"] == CHINGS and draft["items"][0]["brand"] == "Ching's Secret"
    assert client.get(draft["photos"][0]["url"]).content == fake_camera.photo


def test_scan_without_barcode_and_unconfigured_camera(client, fake_camera):
    fake_camera.frames = [jpeg(), jpeg()]
    assert client.post("/camera/scan", params={"timeout": 5}).status_code == 404

    from app.main import app
    del app.dependency_overrides[camera_or_503]
    response = client.get("/camera/status")
    assert response.status_code == 503 and "SARA_CAMERA_URL" in response.json()["detail"]
