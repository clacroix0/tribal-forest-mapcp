"""Offline-testable request policy for one reviewed USDA NAIP pilot segment."""

import time
from collections.abc import Callable, Iterable
from copy import deepcopy

MAX_REQUESTS = 4
MIN_INTERVAL_SECONDS = 1.0
ATTEMPT_TIMEOUT_SECONDS = 15.0
MAX_ATTEMPTS = 2
MAX_BODY_BYTES = 8 * 1024**2


def make_pilot_fetch(
    saved_requests: list[dict],
    fetch_chunks: Callable[..., Iterable[bytes]],
    *,
    clock=time.monotonic,
    sleep=time.sleep,
):
    """Return a fetch function that accepts only the saved requests in order.

    The transport must enforce timeout_seconds and yield bounded chunks.
    This policy caps assembled response bytes and retries TimeoutError only.
    Create a fresh instance per segment; do not share it between workers.
    """
    if not 1 <= len(saved_requests) <= MAX_REQUESTS:
        raise ValueError(f"Pilot requires 1 to {MAX_REQUESTS} saved requests.")

    expected = deepcopy(saved_requests)
    next_index = 0
    last_attempt_start = None
    failed = False

    def fetch(request):
        nonlocal next_index, last_attempt_start, failed

        if failed:
            raise RuntimeError("Pilot stopped after a failed request.")
        if next_index >= len(expected) or request != expected[next_index]:
            failed = True
            raise ValueError("Request does not match the next saved pilot request.")

        try:
            for attempt in range(MAX_ATTEMPTS):
                if last_attempt_start is not None:
                    wait = MIN_INTERVAL_SECONDS - (clock() - last_attempt_start)
                    while wait > 0:
                        sleep(wait)
                        wait = MIN_INTERVAL_SECONDS - (clock() - last_attempt_start)

                last_attempt_start = clock()
                body = bytearray()

                try:
                    chunks = iter(fetch_chunks(
                        deepcopy(expected[next_index]),
                        timeout_seconds=ATTEMPT_TIMEOUT_SECONDS,
                    ))
                    try:
                        for chunk in chunks:
                            if not isinstance(chunk, bytes):
                                raise ValueError("Pilot transport must yield bytes.")
                            if len(chunk) > MAX_BODY_BYTES - len(body):
                                raise ValueError("Pilot response exceeds the byte cap.")
                            body.extend(chunk)
                    finally:
                        close = getattr(chunks, "close", None)
                        if close is not None:
                            close()
                except TimeoutError:
                    if attempt + 1 == MAX_ATTEMPTS:
                        raise
                    continue

                if not body:
                    raise ValueError("Pilot response was empty.")
                next_index += 1
                return bytes(body)
        except Exception:
            failed = True
            raise

    return fetch