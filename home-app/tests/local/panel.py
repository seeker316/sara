"""Stands in for hmi/panel.py: shows the Pi's screen in a browser on this computer. The mouse is the finger."""
import http.server
import io
import json
import os
import threading

import pygame

PORT = int(os.environ.get("SARA_SCREEN_PORT", "18090"))
PAGE = b"""<!doctype html><meta charset="utf-8"><title>SARA screen</title>
<style>body{margin:0;background:#333;display:grid;place-items:center;height:100vh}
img{width:min(100vw,160vh);max-width:1280px;touch-action:none;user-select:none;cursor:pointer}</style>
<img id="s" draggable="false" alt="The Pi's screen"><script>
const s = document.getElementById("s"); let down = false, queue = Promise.resolve(), last = 0;
const send = (what, e) => { const r = s.getBoundingClientRect(), at = (v, a, n, size) => Math.max(0, Math.min(size - 1, Math.floor((v - a) / n * size)));
  const body = JSON.stringify({what, x: at(e.clientX, r.left, r.width, 1280), y: at(e.clientY, r.top, r.height, 800)});
  queue = queue.then(() => fetch("/touch", {method: "POST", headers: {"Content-Type": "application/json"}, body})).catch(() => {}); };
s.onpointerdown = e => { down = true; s.setPointerCapture(e.pointerId); send("down", e); };
s.onpointermove = e => { if (down && Date.now() - last > 25) { last = Date.now(); send("move", e); } };
s.onpointerup = s.onpointercancel = e => { if (down) send("up", e); down = false; };
(async () => { for (let n = 0;;) try {
  const r = await fetch("/frame?after=" + n); n = +r.headers.get("X-Frame"); const old = s.src;
  s.src = URL.createObjectURL(await r.blob()); await s.decode(); URL.revokeObjectURL(old);
} catch { await new Promise(r => setTimeout(r, 1000)); n = 0; } })();
</script>"""
changed = threading.Condition()
state = {"frame": 0, "pixels": None, "touch": None}


class Framebuffer:
    width, height, bits, stride = 1280, 800, 32, 1280 * 4

    def show(self, pixels, _pitch):
        with changed:
            if pixels != state["pixels"]:
                state.update(pixels=bytes(pixels), frame=state["frame"] + 1)
                changed.notify_all()

    def close(self):
        pass


def picture(pixels):
    rgb = pygame.image.tostring(pygame.image.frombuffer(pixels, (1280, 800), "BGRA"), "RGB")
    out = io.BytesIO()
    pygame.image.save(pygame.image.frombuffer(rgb, (1280, 800), "RGB"), out, "x.png")
    return out.getvalue()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", kind="text/plain", **headers):
        self.send_response(code)
        for name, value in dict({"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store"}, **headers).items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(body)

    def ours(self):  # other websites open in the browser must not reach this page
        return self.headers.get("Host") in ("localhost:%d" % PORT, "127.0.0.1:%d" % PORT)

    def do_GET(self):
        if not self.ours():
            return self.reply(403)
        if not self.path.startswith("/frame"):
            return self.reply(200, PAGE, "text/html; charset=utf-8")
        after = int(self.path.rpartition("=")[2] or 0)
        with changed:
            changed.wait_for(lambda: state["frame"] != after and state["pixels"], 20)
            frame, pixels = state["frame"], state["pixels"]
        if not pixels:
            return self.reply(503)
        self.reply(200, picture(pixels), "image/png", X_Frame=frame)

    def do_POST(self):
        if not self.ours() or self.headers.get("Content-Type") != "application/json":
            return self.reply(403)
        touch = json.loads(self.rfile.read(min(200, int(self.headers["Content-Length"]))))
        if touch.get("what") in ("down", "move", "up") and state["touch"]:
            state["touch"](touch["what"], (int(touch["x"]), int(touch["y"])))
        self.reply(204)


def watch_touch(_screen, on_touch):
    state["touch"] = on_touch


server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
