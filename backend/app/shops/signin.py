"""Sign in to a shopping app once, on the Jetson:  python -m app.shops.signin zepto

The app sends the browser back to localhost, so open the printed address on a laptop through
an SSH tunnel (ssh -L 8765:localhost:8765 sara@<jetson>) and enter the phone number and OTP on
the app's own page. The sign-in never leaves the Jetson: it is saved (mode 600) where SARA
reads it, and nothing of it is printed.

    In Docker on the Jetson (the port is published on the Jetson itself only):
    docker compose run --rm -p 127.0.0.1:8765:8765 backend python -m app.shops.signin zepto --listen 0.0.0.0

    python -m app.shops.signin zepto --addresses   # list saved addresses, for address_id in shops.yaml
    python -m app.shops.signin zepto --sign-out
"""

import argparse
import base64
import hashlib
import http.server
import json
import secrets
import sys
import time
import urllib.parse

import httpx

from app.shops.mcp import McpClient, save_sign_in
from app.shops.registry import get_shop_registry

SERVERS = {
    "zepto": {"auth": "https://auth.zepto.co.in", "register": "/register", "authorize": "/authorize",
              "token": "/token", "revoke": "/revoke", "scope": "tools:read tools:write",
              "resource": "https://mcp.zepto.co.in", "json": False, "addresses": "list_saved_addresses"},
    "instamart": {"auth": "https://mcp.swiggy.com", "register": "/auth/register", "authorize": "/auth/authorize",
                  "token": "/auth/token", "revoke": "/auth/logout", "scope": "mcp:tools", "resource": None,
                  "json": True, "addresses": "get_addresses"},
}


def _post(server: dict, path: str, body: dict) -> httpx.Response:
    url = server["auth"] + path
    return httpx.post(url, json=body, timeout=30) if server["json"] else httpx.post(url, data=body, timeout=30)


def sign_in(app_id: str, adapter: str, file, port: int, listen: str = "127.0.0.1") -> None:
    server = SERVERS[adapter]
    back = f"http://localhost:{port}/callback"
    reply = httpx.post(server["auth"] + server["register"], timeout=30, json={
        "client_name": "SARA home assistant", "redirect_uris": [back], "scope": server["scope"],
        "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"]})
    if reply.status_code >= 300:
        raise SystemExit(f"The app refused to register SARA ({reply.status_code})")
    client, state, proof = reply.json()["client_id"], secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).decode().rstrip("=")
    query = {"response_type": "code", "client_id": client, "redirect_uri": back, "scope": server["scope"],
             "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    if server["resource"]:
        query["resource"] = server["resource"]
    print("Open this address in the browser (through the SSH tunnel), within 10 minutes:\n\n"
          + server["auth"] + server["authorize"] + "?" + urllib.parse.urlencode(query) + "\n", flush=True)
    answer: dict = {}

    class Back(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            got = dict(urllib.parse.parse_qsl(url.query))
            good = url.path == "/callback" and secrets.compare_digest(got.get("state", "").encode(), state.encode())
            if good:
                answer.update(got)
            self.send_response(200 if good else 404)
            self.end_headers()
            self.wfile.write(b"Signed in to SARA. You can close this page." if good else b"Not found")

        def log_message(self, *args):
            pass  # the address holds the sign-in code: never log it

    with http.server.HTTPServer((listen, port), Back) as listener:
        listener.timeout, end = 5, time.time() + 600
        while not answer and time.time() < end:
            listener.handle_request()
    if "code" not in answer:
        raise SystemExit("Not signed in")
    body = {"grant_type": "authorization_code", "code": answer["code"], "redirect_uri": back, "client_id": client,
            "code_verifier": proof}
    if server["resource"]:
        body["resource"] = server["resource"]
    reply = _post(server, server["token"], body)
    if reply.status_code != 200:
        raise SystemExit(f"The app refused the sign-in ({reply.status_code})")
    got = reply.json()
    save_sign_in(file, {"client": client, "access": got["access_token"], "refresh": got.get("refresh_token"),
                        "lasts": got.get("expires_in"), "since": time.time()})
    print(f"Signed in. Saved to {file}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sign in to a shopping app for SARA")
    parser.add_argument("app", help="the app's id in shops.yaml, e.g. zepto")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--listen", default="127.0.0.1",
                        help="0.0.0.0 inside the container (publish the port on 127.0.0.1 only)")
    parser.add_argument("--addresses", action="store_true", help="list your saved addresses")
    parser.add_argument("--sign-out", action="store_true")
    args = parser.parse_args()
    registry = get_shop_registry()
    spec = registry.spec(args.app)
    if spec.adapter not in SERVERS:
        raise SystemExit(f"No sign-in for adapter '{spec.adapter}'")
    server, file = SERVERS[spec.adapter], registry.sign_in_file(spec)
    if args.sign_out:
        if file.is_file():
            tokens = json.loads(file.read_text())
            _post(server, server["revoke"], {"token": tokens.get("refresh") or "", "client_id": tokens.get("client")})
            file.unlink()
        print("Signed out.")
        return
    if args.addresses:
        app = registry.app(spec.id)
        client: McpClient = app.client
        client.connect()
        result = client.call(server["addresses"])
        print(json.dumps(result["data"], indent=2, ensure_ascii=False) if result["data"] else result["text"])
        return
    sign_in(spec.id, spec.adapter, file, args.port, args.listen)


if __name__ == "__main__":
    sys.exit(main())
