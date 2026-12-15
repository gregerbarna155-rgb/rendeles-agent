"""Gmail API elérés (OAuth, olvasás, címkézés)."""
import base64
import logging
import os

log = logging.getLogger(__name__)
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]  # olvasás + címkézés (törölni nem tud)


class GmailClient:
    def __init__(self, credentials_file: str, token_file: str):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        creds = None
        if os.path.exists(token_file):
            creds = Credentials.from_authorized_user_file(token_file, SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists(credentials_file):
                    raise FileNotFoundError(
                        f"Hiányzik a Gmail OAuth fájl: {credentials_file} (lásd TELEPITES.md, 2. lépés)")
                flow = InstalledAppFlow.from_client_secrets_file(credentials_file, SCOPES)
                creds = flow.run_local_server(port=0)  # böngészőben kell egyszer jóváhagyni
            os.makedirs(os.path.dirname(token_file) or ".", exist_ok=True)
            with open(token_file, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        self.svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self._label_cache = {}

    @staticmethod
    def _exec(req):
        """Végrehajtás újrapróbálással: a Gmail percenkénti korlátjánál (403/429 rateLimitExceeded) vár."""
        import time
        from googleapiclient.errors import HttpError
        for i in range(6):
            try:
                return req.execute(num_retries=3)
            except HttpError as e:
                status = getattr(e.resp, "status", 0)
                if status in (403, 429) and "rate" in str(e).lower() and i < 5:
                    log.warning("Gmail korlát (%s), %d mp várakozás", status, 30 * (i + 1))
                    time.sleep(30 * (i + 1))
                    continue
                raise

    def search(self, query: str, max_results: int = 500) -> list:
        ids, token = [], None
        while True:
            resp = self._exec(self.svc.users().messages().list(
                userId="me", q=query, maxResults=max_results, pageToken=token))
            ids += [m["id"] for m in resp.get("messages", [])]
            token = resp.get("nextPageToken")
            if not token or len(ids) >= 500:
                return ids

    def get(self, message_id: str) -> dict:
        return self._exec(self.svc.users().messages().get(userId="me", id=message_id, format="full"))

    def meta(self, message_id: str) -> dict:
        """Csak a fejlécek (tárgy, feladó, dátum) a kezelőfelület levéllistájához; olcsó Gmail-hívás, MI nélkül."""
        m = self.svc.users().messages().get(userId="me", id=message_id, format="metadata",
                                            metadataHeaders=["Subject", "From", "Date"]).execute()
        h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
        ts = int(m.get("internalDate", 0)) / 1000 if m.get("internalDate") else None
        from datetime import datetime
        return {"subject": h.get("subject", ""), "sender": h.get("from", ""),
                "date": datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else h.get("date", "")}

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        att = self._exec(self.svc.users().messages().attachments().get(
            userId="me", messageId=message_id, id=attachment_id))
        return base64.urlsafe_b64decode(att["data"])

    def _label_id(self, name: str) -> str:
        if name in self._label_cache:
            return self._label_cache[name]
        for lb in self.svc.users().labels().list(userId="me").execute().get("labels", []):
            self._label_cache[lb["name"]] = lb["id"]
        if name not in self._label_cache:
            lb = self.svc.users().labels().create(userId="me", body={"name": name}).execute()
            self._label_cache[name] = lb["id"]
        return self._label_cache[name]

    def add_label(self, message_id: str, name: str):
        if not name:
            return
        try:
            self._exec(self.svc.users().messages().modify(
                userId="me", id=message_id, body={"addLabelIds": [self._label_id(name)]}))
        except Exception as e:  # a címkézés nem kritikus
            log.warning("Nem sikerült címkézni (%s): %s", name, e)
