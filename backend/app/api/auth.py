"""Shared access token for the API (the HMI, phones and the camera bridge all send it).

Set SARA_API_TOKEN (in the Jetson's secrets file) and every endpoint except /health needs the
header `X-Sara-Token: <token>`. Without it set, the API is open: fine on the PC, not on the
home network. Traffic is plain HTTP, so never expose the port to the internet.
"""

import hmac
from typing import Optional

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader

from app.config import get_settings

_token_header = APIKeyHeader(name="X-Sara-Token", auto_error=False,
                             description="The shared token from SARA_API_TOKEN")


def require_token(token: Optional[str] = Security(_token_header)) -> None:
    expected = get_settings().api_token
    if not expected:
        return
    if not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(401, "Wrong or missing token (header X-Sara-Token)")
