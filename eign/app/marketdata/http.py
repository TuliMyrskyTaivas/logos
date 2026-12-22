from __future__ import annotations

import ssl
import urllib.parse
import urllib.request

USER_AGENT = "eign/0.1 (private portfolio service)"
MOEX_HOST = "iss.moex.com"


def _ssl_context(url: str) -> ssl.SSLContext | None:
    # Temporary: the MOEX certificate chain is rejected by the local trust
    # store; remove this bypass once the trust issue is fixed.
    if urllib.parse.urlparse(url).hostname == MOEX_HOST:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    return None


def fetch_text(
    url: str,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
) -> str:
    """Fetch a URL and return the decoded body.

    Both MOEX ISS and CBR reject requests without a browser-like user agent.
    Additional headers are used for authenticated services such as gûldvegt.
    """
    request_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/xml, text/xml, */*",
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    context = _ssl_context(url)
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="replace")


class TextFetcherImpl:
    """Fetcher bound to a specific timeout and optional request headers."""

    def __init__(self, timeout: float, headers: dict[str, str] | None = None) -> None:
        self._timeout = timeout
        self._headers = dict(headers) if headers else None

    def __call__(self, url: str) -> str:
        return fetch_text(url, timeout=self._timeout, headers=self._headers)


def make_fetcher(
    timeout: float, headers: dict[str, str] | None = None
) -> TextFetcherImpl:
    """Return a fetcher bound to a specific timeout and optional headers."""
    return TextFetcherImpl(timeout, headers=headers)
