"""Talks to a shopping app's official MCP server (JSON-RPC over HTTP, OAuth sign-in).

Built from the client tried against the real Zepto (docs/zepto-ordering.md on the
zepto-ordering branch). Each adapter lists the tools it may call; a tool that places an order
is never on that list. The sign-in file holds the tokens: it is written with mode 600 and its
contents are never logged.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from app.shops.base import ShopError, SignInNeeded

log = logging.getLogger("sara.shops")

PROTOCOL = "2025-06-18"
# Never callable through this client, whatever an adapter lists: these spend money.
NEVER = frozenset({"checkout", "confirm_order", "create_order", "create_online_payment_order", "place_order"})


def save_sign_in(path: Path, data: dict) -> None:
    """Write the sign-in file readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = str(path) + ".new"
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)
    os.replace(temporary, path)


class McpClient:
    def __init__(self, server: str, token_url: str, sign_in_file: Path, allowed: set[str], *,
                 resource: Optional[str] = None, json_token_body: bool = False, timeout: float = 30,
                 http: Optional[httpx.Client] = None):
        self.server, self.token_url, self.file = server, token_url, Path(sign_in_file)
        self.allowed = set(allowed) - NEVER
        self.resource, self.json_token_body = resource, json_token_body
        self.http = http or httpx.Client(timeout=timeout, follow_redirects=False)
        self.session_id: Optional[str] = None
        self.number = 0
        self._sign_in: Optional[dict] = None

    # --- sign-in -------------------------------------------------------------------------
    def signed_in(self) -> bool:
        return self.file.is_file()

    def _tokens(self) -> dict:
        if self._sign_in is None:
            try:
                self._sign_in = json.loads(self.file.read_text())
            except FileNotFoundError:
                raise SignInNeeded("Not signed in") from None
            except ValueError:
                raise SignInNeeded("The sign-in file is damaged: sign in again") from None
        return self._sign_in

    def _renew(self) -> None:
        tokens = self._tokens()
        body = {"grant_type": "refresh_token", "refresh_token": tokens.get("refresh") or ""}
        if tokens.get("client"):
            body["client_id"] = tokens["client"]
        if self.resource:
            body["resource"] = self.resource
        try:
            reply = (self.http.post(self.token_url, json=body) if self.json_token_body
                     else self.http.post(self.token_url, data=body))
        except httpx.HTTPError as exc:
            raise ShopError(f"Could not reach the sign-in server: {type(exc).__name__}") from exc
        if reply.status_code != 200:
            raise SignInNeeded("The sign-in has ended: sign in again")
        got = reply.json()
        tokens.update(access=got["access_token"], refresh=got.get("refresh_token") or tokens.get("refresh"),
                      lasts=got.get("expires_in"), since=time.time())
        save_sign_in(self.file, tokens)
        log.info("renewed the sign-in for %s", self.server)

    # --- JSON-RPC ------------------------------------------------------------------------
    def _rpc(self, method: str, params: dict, notify: bool = False) -> Any:
        self.number += 1
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            body["id"] = self.number
        headers = {"Authorization": "Bearer " + self._tokens().get("access", ""), "MCP-Protocol-Version": PROTOCOL,
                   "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        try:
            reply = self.http.post(self.server, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ShopError(f"Could not reach the app: {type(exc).__name__}") from exc
        if reply.status_code in (401, 419):
            raise SignInNeeded("The sign-in has ended")
        if reply.status_code >= 300:
            raise ShopError(f"The app answered {reply.status_code}")
        self.session_id = reply.headers.get("Mcp-Session-Id") or self.session_id
        if notify:
            return None
        text = reply.text
        if "event-stream" in reply.headers.get("Content-Type", ""):
            events = ["\n".join(line[5:].strip() for line in event.splitlines() if line.startswith("data:"))
                      for event in text.replace("\r\n", "\n").split("\n\n")]
            text = next((e for e in events if e and json.loads(e).get("id") == self.number), "{}")
        try:
            answer = json.loads(text)
        except ValueError:
            raise ShopError("The app's answer was not JSON") from None
        if "result" not in answer:
            error = answer.get("error") or {}
            if error.get("code") == -32001:
                raise SignInNeeded("The sign-in has ended")
            raise ShopError("The app could not do that")
        return answer["result"]

    def connect(self) -> None:
        """Start a session. This is the only place that renews the sign-in."""
        hello = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "sara", "version": "0.1"}}
        self.session_id = None
        try:
            self._rpc("initialize", hello)
        except SignInNeeded:
            self._renew()
            self.session_id = None
            self._rpc("initialize", hello)
        self._rpc("notifications/initialized", {}, notify=True)

    def call(self, name: str, **arguments) -> dict:
        """Call an allowed tool. Returns {"text": ..., "data": structuredContent or None}."""
        if name in NEVER or name not in self.allowed:
            raise ShopError(f"{name} is not allowed")
        if self.session_id is None:
            self.connect()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(part.get("text", "") for part in result.get("content", []) if isinstance(part, dict))
        if result.get("isError"):
            raise ShopError(f"{name} failed")  # the app's words stay out of logs and prompts
        return {"text": text, "data": result.get("structuredContent")}

    def preview_order(self, name: str, arguments: dict) -> str:
        """Zepto only: its bill comes from create_order with confirmOrder false. The flag is set
        here, never by the caller, so this can't place an order."""
        if name != "create_order":
            raise ShopError(f"{name} is not a bill preview")
        if self.session_id is None:
            self.connect()
        result = self._rpc("tools/call", {"name": name, "arguments": {**arguments, "confirmOrder": False}})
        text = "\n".join(part.get("text", "") for part in result.get("content", []) if isinstance(part, dict))
        if result.get("isError"):
            raise ShopError("The bill could not be made")
        return text
