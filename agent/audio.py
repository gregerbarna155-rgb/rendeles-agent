"""Hangfájl letöltése linkről vagy csatolmányból."""
import hashlib
import logging
import mimetypes
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import requests

log = logging.getLogger(__name__)
AUDIO_SRC_RE = re.compile(
    r'(?:src|href)\s*=\s*["\']([^"\']+\.(?:mp3|wav|m4a|ogg|opus|wma|aac|flac)[^"\']*)["\']', re.I)


def _safe_name(message_id: str, hint: str, content_type: str) -> str:
    ext = Path(unquote(urlparse(hint).path)).suffix.lower()
    if not ext or len(ext) > 6:
        ext = mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or ".mp3"
    return f"{message_id}{ext}"


def download_link(url: str, message_id: str, dest_dir: str, timeout: int = 120, headers=None) -> Path:
    Path(dest_dir).mkdir(parents=True, exist_ok=True)
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 rendeles-agent"})
    sess.headers.update(headers or {})
    r = sess.get(url, timeout=timeout, stream=True, allow_redirects=True)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "")
    # [TIPP] Ha a link egy weboldalra mutat (lejátszó), megkeressük benne a hangfájlt.
    if "text/html" in ctype:
        page = r.text
        m = AUDIO_SRC_RE.search(page)
        if not m:
            raise RuntimeError(f"A link weboldalra mutat, de nem találtam benne hangfájlt: {url}")
        audio_url = urljoin(r.url, m.group(1))
        log.info("Lejátszó oldalról kinyert hanglink: %s", audio_url)
        r = sess.get(audio_url, timeout=timeout, stream=True)
        r.raise_for_status()
        ctype = r.headers.get("Content-Type", "")
        url = audio_url
    path = Path(dest_dir) / _safe_name(message_id, r.url or url, ctype)
    size = 0
    with open(path, "wb") as f:
        for chunk in r.iter_content(1 << 16):
            f.write(chunk)
            size += len(chunk)
    if size < 1000:
        raise RuntimeError(f"Gyanúsan kicsi letöltött fájl ({size} bájt): {url}")
    log.info("Letöltve: %s (%.1f KB)", path, size / 1024)
    return path


def save_bytes(data: bytes, message_id: str, filename: str, dest_dir: str) -> Path:
    Path(dest_dir).mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix or ".mp3"
    path = Path(dest_dir) / f"{message_id}{ext}"
    path.write_bytes(data)
    return path


def sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()
