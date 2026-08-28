import io
import time
from collections import deque

import pandas as pd
import requests

from . import config


class TracerfyAuthError(RuntimeError):
    """Raised on 401 — bad or missing API key. Not retried."""


class TracerfyError(RuntimeError):
    """Raised when a request ultimately fails after retries."""


class _SubmissionRateLimiter:
    """Keeps us under Tracerfy's 10 POST /trace/ requests per 5-minute window."""

    def __init__(self, max_per_window: int, window_seconds: int = 300):
        self.max_per_window = max_per_window
        self.window_seconds = window_seconds
        self._timestamps: deque[float] = deque()

    def wait_for_slot(self):
        now = time.monotonic()
        while self._timestamps and now - self._timestamps[0] > self.window_seconds:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_per_window:
            sleep_for = self.window_seconds - (now - self._timestamps[0]) + 1
            if sleep_for > 0:
                time.sleep(sleep_for)
            return self.wait_for_slot()
        self._timestamps.append(time.monotonic())


_trace_submission_limiter = _SubmissionRateLimiter(config.MAX_TRACE_SUBMISSIONS_PER_5MIN)


def _headers():
    return {"Authorization": f"Bearer {config.TRACERFY_API_KEY}"}


def _request_with_retries(method: str, url: str, auth: bool = True, **kwargs) -> requests.Response:
    attempt = 0
    while True:
        attempt += 1
        try:
            headers = _headers() if auth else {}
            resp = requests.request(method, url, headers=headers, timeout=60, **kwargs)
        except requests.RequestException as exc:
            if attempt >= config.MAX_RETRY_ATTEMPTS:
                raise TracerfyError(f"Network error after {attempt} attempts: {exc}") from exc
            time.sleep(config.RETRY_BASE_BACKOFF_SECONDS * attempt)
            continue

        if resp.status_code == 401:
            raise TracerfyAuthError("Tracerfy rejected the API key (401 Unauthorized)")

        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 0)) or int(
                (resp.json().get("retry_after_seconds") if resp.content else 0) or 5
            )
            if attempt >= config.MAX_RETRY_ATTEMPTS:
                raise TracerfyError("Rate limited repeatedly; giving up")
            time.sleep(retry_after)
            continue

        if resp.status_code == 503:
            if attempt >= config.MAX_RETRY_ATTEMPTS:
                raise TracerfyError("Tracerfy upstream unavailable (503) after retries")
            time.sleep(config.RETRY_BASE_BACKOFF_SECONDS * attempt)
            continue

        if resp.status_code >= 400:
            raise TracerfyError(f"{method} {url} failed: {resp.status_code} {resp.text[:500]}")

        return resp


def submit_trace(
    addresses: pd.DataFrame,
    trace_type: str = "advanced",
    name_columns: tuple[str, str] | None = None,
) -> str:
    """
    addresses must have columns: trace_id, clean_street, clean_city, clean_state, clean_zip.

    name_columns, if given, is (first_name_col, last_name_col) — column names already
    present in addresses — and is required by Tracerfy for trace_type="normal".
    Returns the queue_id for polling.
    """
    columns = ["trace_id", "clean_street", "clean_city", "clean_state", "clean_zip"]
    if name_columns:
        columns += list(name_columns)

    csv_buf = io.StringIO()
    addresses[columns].to_csv(csv_buf, index=False)
    csv_bytes = csv_buf.getvalue().encode("utf-8")

    _trace_submission_limiter.wait_for_slot()

    data = {
        "address_column": "clean_street",
        "city_column": "clean_city",
        "state_column": "clean_state",
        "zip_column": "clean_zip",
        "trace_type": trace_type,
    }
    if name_columns:
        data["first_name_column"], data["last_name_column"] = name_columns
        # Confirmed live: Tracerfy requires a mail_address_column for normal/custom
        # traces (they skip owner identification, so they need somewhere to match
        # the given name against). We only have one address per row, so we point
        # the mailing address at the same property address.
        data["mail_address_column"] = "clean_street"
        data["mail_city_column"] = "clean_city"
        data["mail_state_column"] = "clean_state"

    resp = _request_with_retries(
        "POST",
        f"{config.TRACERFY_BASE_URL}/trace/",
        files={"csv_file": ("batch.csv", csv_bytes, "text/csv")},
        data=data,
    )
    return resp.json()["queue_id"]


def poll_queue(queue_id: str) -> dict:
    """
    Blocks until the batch trace queue finishes; returns its metadata dict.

    NOTE: GET /queue/:id itself returns the raw result rows directly (no
    "pending" wrapper), only once the queue is done. To know *whether* it's
    done, we poll GET /queues/ (the account's queue list) and look up this
    queue_id's `pending` flag there instead.
    """
    time.sleep(config.POLL_INITIAL_WAIT_SECONDS)
    deadline = time.monotonic() + config.POLL_TIMEOUT_SECONDS
    while True:
        resp = _request_with_retries("GET", f"{config.TRACERFY_BASE_URL}/queues/")
        for item in resp.json():
            if str(item.get("id")) == str(queue_id):
                if not item.get("pending", True):
                    return item
                break
        else:
            raise TracerfyError(f"Queue {queue_id} not found in account queue list")
        if time.monotonic() > deadline:
            raise TracerfyError(f"Queue {queue_id} timed out after {config.POLL_TIMEOUT_SECONDS}s")
        time.sleep(config.POLL_INTERVAL_SECONDS)


def get_queue_rows(queue_id: str) -> pd.DataFrame:
    """Fetches the final per-address result rows for a completed trace queue."""
    resp = _request_with_retries("GET", f"{config.TRACERFY_BASE_URL}/queue/{queue_id}")
    rows = resp.json()
    return pd.DataFrame(rows)


def download_csv(download_url: str) -> pd.DataFrame:
    # download_url points at a pre-signed CDN object (different host than
    # tracerfy.com), not the Tracerfy API itself. Sending our Bearer token
    # along with it makes DigitalOcean Spaces reject the request with a 400.
    resp = _request_with_retries("GET", download_url, auth=False)
    return pd.read_csv(io.StringIO(resp.text))


def submit_dnc_scrub(phones: list[str]) -> str:
    """Submits a list of phone numbers for DNC/TCPA scrubbing. Returns dnc_queue_id."""
    resp = _request_with_retries(
        "POST",
        f"{config.TRACERFY_BASE_URL}/dnc/scrub/",
        json={"phones": phones},
    )
    return resp.json()["dnc_queue_id"]


def poll_dnc_queue(dnc_queue_id: str) -> dict:
    time.sleep(config.POLL_INITIAL_WAIT_SECONDS)
    deadline = time.monotonic() + config.POLL_TIMEOUT_SECONDS
    while True:
        resp = _request_with_retries("GET", f"{config.TRACERFY_BASE_URL}/dnc/queue/{dnc_queue_id}")
        data = resp.json()
        if not data.get("pending", True):
            return data
        if time.monotonic() > deadline:
            raise TracerfyError(f"DNC queue {dnc_queue_id} timed out after {config.POLL_TIMEOUT_SECONDS}s")
        time.sleep(config.POLL_INTERVAL_SECONDS)
