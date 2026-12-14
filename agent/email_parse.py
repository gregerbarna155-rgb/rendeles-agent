"""E-mail tartalom feldolgozása: szöveg, linkek, hangfájl-link kiválasztása."""
import base64
import html
import re
from dataclasses import dataclass, field

URL_RE = re.compile(r'https?://[^\s<>"\')\]]+', re.IGNORECASE)
HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
AUDIO_MIME_PREFIX = "audio/"
AUDIO_EXT_RE = re.compile(r"\.(mp3|wav|m4a|ogg|opus|wma|aac|flac)$", re.IGNORECASE)


@dataclass
class Attachment:
    filename: str
    mime_type: str
    attachment_id: str


@dataclass
class ParsedEmail:
    message_id: str
    subject: str = ""
    sender: str = ""
    date: str = ""
    text: str = ""
    html: str = ""
    links: list = field(default_factory=list)
    audio_attachments: list = field(default_factory=list)


def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def parse_gmail_message(msg: dict) -> ParsedEmail:
    """A Gmail API `messages.get(format='full')` válaszát dolgozza fel."""
    payload = msg.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    pe = ParsedEmail(
        message_id=msg["id"],
        subject=headers.get("subject", ""),
        sender=headers.get("from", ""),
        date=headers.get("date", ""),
    )

    def walk(part):
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        fname = part.get("filename") or ""
        if body.get("attachmentId") and (mime.startswith(AUDIO_MIME_PREFIX) or AUDIO_EXT_RE.search(fname)):
            pe.audio_attachments.append(Attachment(fname or "audio", mime, body["attachmentId"]))
        elif mime == "text/plain" and body.get("data"):
            pe.text += _b64(body["data"]) + "\n"
        elif mime == "text/html" and body.get("data"):
            pe.html += _b64(body["data"]) + "\n"
        for p in part.get("parts", []) or []:
            walk(p)

    walk(payload)
    pe.links = extract_links(pe.text, pe.html)
    if pe.html:
        # A VCC levelek sima szöveges része csak "View email in html format" + leiratkozó link;
        # az adatok (Név, Cím, Telefonszáma, Rekord azonosító) a HTML részben vannak.
        ht = html_to_text(pe.html)
        if len(ht) > len(pe.text.strip()) or not re.search(r"Telefonsz|N[eé]v\s*:", pe.text, re.I):
            pe.text = ht
    return pe


def html_to_text(h: str) -> str:
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    return html.unescape(re.sub(r"[ \t]+", " ", h)).strip()


def extract_links(text: str, html_body: str) -> list:
    links = []
    for raw in HREF_RE.findall(html_body or "") + URL_RE.findall(html_body or "") + URL_RE.findall(text or ""):
        url = html.unescape(raw).strip().rstrip(".,;")
        if url.lower().startswith("http") and url not in links:
            links.append(url)
    return links


def unwrap_tracking_link(url: str) -> str:
    """A levélküldő (pl. vcc-mailer.eu) kattintáskövető linkjéből kibontja a valódi célcímet.
    Formátum: https://email.vcc-mailer.eu/c/<base64(zlib(query))>, a query 'l' paramétere a cél.
    Ha nem sikerül, az eredeti linket adja vissza (azt a letöltő átirányítással is követi)."""
    import zlib
    from urllib.parse import parse_qs, urlparse
    try:
        u = urlparse(url)
        if "/c/" not in u.path:
            return url
        token = u.path.split("/c/", 1)[1].split("/")[0]
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        qs = parse_qs(zlib.decompressobj().decompress(raw).decode("utf-8", "replace"))
        target = qs.get("l", [None])[0]
        return target if target and target.startswith("http") else url
    except Exception:
        return url


def pick_audio_link(links: list, patterns: list):
    """Az első link, ami a minták közül a legkorábbira illeszkedik (a minták sorrendje = prioritás).
    A kattintáskövető linkeket kibontva is vizsgálja; az eredeti (levélben szereplő) linket adja vissza."""
    pairs = [(u, unwrap_tracking_link(u)) for u in links]
    for pat in patterns:
        rx = re.compile(pat, re.IGNORECASE)
        for orig, real in pairs:
            if rx.search(real):
                return orig
        for orig, real in pairs:
            if rx.search(orig) and real == orig:
                return orig
    return None
