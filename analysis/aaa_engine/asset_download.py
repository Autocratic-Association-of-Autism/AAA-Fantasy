"""Bounded, retryable downloads of public nflverse GitHub release assets."""
from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504, 618}


def download_asset(url, *, user_agent, timeout, max_bytes, attempts=3):
    """Retry the original asset URL, never a previously signed redirect.

    The cache-busting parameter is unique on retries so cached expired
    GitHub release redirects are bypassed. Validation stays with callers.
    """
    if attempts < 1:
        raise ValueError("attempts must be positive")
    for attempt in range(attempts):
        request_url = url
        if attempt:
            parts = urllib.parse.urlsplit(url)
            query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            query.append(("_aaa_retry", uuid.uuid4().hex))
            request_url = urllib.parse.urlunsplit(parts._replace(
                query=urllib.parse.urlencode(query)))
        req = urllib.request.Request(request_url, headers={
            "User-Agent": user_agent,
            "Accept": "application/octet-stream",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            retryable = exc.code in RETRYABLE_HTTP or (
                exc.code in (401, 403) and
                ("expired" in str(exc).lower() or
                 bool(exc.headers and exc.headers.get("Retry-After"))))
            if not retryable or attempt == attempts - 1:
                exc.add_note(f"nflverse asset {url}; attempt {attempt + 1}/{attempts}")
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == attempts - 1:
                exc.add_note(f"nflverse asset {url}; attempt {attempt + 1}/{attempts}")
                raise
        else:
            if len(data) > max_bytes:
                raise ValueError(f"nflverse asset exceeds {max_bytes} bytes: {url}")
            return data
        time.sleep(2 ** attempt)
