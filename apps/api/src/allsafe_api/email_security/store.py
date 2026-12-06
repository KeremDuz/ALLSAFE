"""Content-addressed, durable storage for the original message bytes."""

import hashlib
import os
import re
import tempfile
from pathlib import Path

_DIGEST = re.compile(r"[0-9a-f]{64}")


class MessageStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _path(self, digest: str) -> Path:
        if not _DIGEST.fullmatch(digest):
            raise ValueError("invalid_digest")
        return self.root / digest[:2] / f"{digest}.eml"

    def put(self, data: bytes) -> str:
        """Write the bytes durably (fsync, atomic rename) and return their SHA-256.

        The caller may acknowledge the message only after this returns.
        """
        digest = hashlib.sha256(data).hexdigest()
        target = self._path(digest)
        if target.exists() and target.stat().st_size == len(data):
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        pending: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                pending = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == "posix":
                pending.chmod(0o600)
            os.replace(pending, target)
            pending = None
            if os.name == "posix":
                directory = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
        return digest

    def get(self, digest: str) -> bytes:
        data = self._path(digest).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("store_integrity_error")
        return data
