"""One error type for everything the API reports. Every failure carries a code and a human sentence."""

import sys
import time


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def log(event: str, **fields) -> None:
    """Structured-ish log line on stderr. stdout is reserved for the READY line."""
    parts = " ".join(f"{k}={v!r}" for k, v in fields.items())
    print(f"{time.strftime('%H:%M:%S')} {event} {parts}".rstrip(), file=sys.stderr, flush=True)
