"""The pantry camera, through the Jetson: the screen and phones never talk to it directly."""

from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from sqlmodel import Session

from app import choices
from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import http_errors
from app.api.drafts import DraftRead, to_read
from app.barcode.lookup import BarcodeInfo, BarcodeSource, get_barcode_sources, lookup_barcode
from app.camera.esp32 import CameraError, CameraNotConfigured, Esp32Camera, get_camera
from app.camera.scan import scan_for_barcode
from app.config import get_settings
from app.db.session import get_session
from app.ingest import drafts as draft_service
from app.ingest.trip import analyze_trip

router = APIRouter(prefix="/camera", tags=["camera"])


def camera_or_503() -> Esp32Camera:
    try:
        return get_camera()
    except CameraNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc


def _camera_call(work):
    try:
        return work()
    except CameraError as exc:
        raise HTTPException(502, str(exc)) from exc


class LightRequest(BaseModel):
    on: bool


class ScanResult(BaseModel):
    code: str
    format: str
    info: BarcodeInfo


@router.get("/status")
def status(camera: Esp32Camera = Depends(camera_or_503)):
    """Firmware version, Wi-Fi signal, uptime and light, as the camera reports them."""
    return _camera_call(camera.status)


@router.post("/light")
def light(body: LightRequest, camera: Esp32Camera = Depends(camera_or_503)):
    """The camera's LED; it switches itself off after a minute."""
    return {"on": _camera_call(lambda: camera.set_light(body.on))}


@router.get("/photo", response_class=Response)
def photo(light: bool = False, camera: Esp32Camera = Depends(camera_or_503)):
    """A fresh JPEG from the camera (light=true for a dark shelf)."""
    return Response(_camera_call(lambda: camera.capture(light=light)), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@router.get("/stream")
def stream(size: str = Query("vga", pattern="^(vga|svga|sxga)$"), camera: Esp32Camera = Depends(camera_or_503)):
    """Live video passed through from the camera (multipart JPEG), for the touch screen."""
    chunks = camera.stream(size)
    try:
        first = next(chunks)
    except (CameraError, StopIteration) as exc:
        raise HTTPException(502, f"No video from the camera: {exc}") from exc

    def relay():
        yield first
        try:
            yield from chunks
        except CameraError:
            return  # the viewer just sees the video stop

    return StreamingResponse(relay(), media_type="multipart/x-mixed-replace;boundary=frame")


@router.post("/scan", response_model=ScanResult)
def scan(timeout: float = Query(20, ge=2, le=120), camera: Esp32Camera = Depends(camera_or_503),
         session: Session = Depends(get_session), sources: list[BarcodeSource] = Depends(get_barcode_sources)):
    """Hold a product to the camera: reads its barcode from the live video and looks it up."""
    hit = _camera_call(lambda: scan_for_barcode(camera, timeout_s=timeout))
    if hit is None:
        raise HTTPException(404, "No barcode found. Hold it flat and steady, or type the number.")
    return ScanResult(code=hit.code, format=hit.format, info=lookup_barcode(session, hit.code, sources))


@router.post("/draft", response_model=DraftRead, status_code=201)
def draft_from_camera(
    hints: Optional[str] = Form(None),
    single_item: bool = Form(False),
    light: bool = Form(False, description="Switch the LED on for the photo"),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    camera: Esp32Camera = Depends(camera_or_503),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """Take a photo with the camera, run barcodes + AI on it, and save it as a draft for review."""
    settings = get_settings()
    picture = _camera_call(lambda: camera.capture(light=light))
    with http_errors():
        analysis = analyze_trip(session, [picture], [], lambda: registry.provider(model or choices.chosen(session, choices.PHOTO_MODEL)), sources, hints=hints,
                                single_item=single_item, image_max_side=settings.ai_image_max_side,
                                bill_max_pages=settings.bill_max_pages)
    draft = draft_service.create_draft(session, settings.uploads_dir, [picture], analysis, hints=hints,
                                       source="camera")
    return to_read(session, draft)
