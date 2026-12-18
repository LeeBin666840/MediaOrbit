"""Only publish a media file after a complete, successful transfer."""
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def save_chunks(target, chunks, *, expected=None, minimum=1):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False)
    partial = Path(temporary.name)
    try:
        with temporary as stream:
            for chunk in chunks:
                if chunk:
                    stream.write(chunk)
            size = stream.tell()
        if size < minimum or (expected is not None and size != expected):
            raise ValueError(f"Incomplete media file: received {size}, expected {expected or minimum}")
        partial.replace(target)
        return size
    finally:
        partial.unlink(missing_ok=True)


def save_response(response, target, *, minimum=1):
    with response:
        if response.status_code not in (200, 206):
            raise ValueError(f"Media HTTP {response.status_code}")
        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if mime.startswith("text/") or "json" in mime or "xml" in mime:
            raise ValueError(f"Unexpected media type: {mime}")
        length = response.headers.get("Content-Length")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            length = None
        if response.status_code == 206:
            match = re.fullmatch(r"bytes 0-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if not match or int(match[1]) + 1 != int(match[2]):
                raise ValueError("Partial media response")
            length = match[2]
        return save_chunks(target, response.iter_content(chunk_size=128 * 1024),
                           expected=int(length) if length else None, minimum=minimum)
