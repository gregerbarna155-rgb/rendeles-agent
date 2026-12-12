import logging
import time

log = logging.getLogger(__name__)


class GoogleSheetsSink:
    """Sor hozzáfűzése egy meglévő Google táblázat munkalapjának aljára."""

    def __init__(self, cfg, headers):
        import gspread
        gc = gspread.service_account(filename=cfg["service_account_file"])
        sh = gc.open_by_key(cfg["spreadsheet_id"])
        name = cfg.get("worksheet", "Rendelések")
        try:
            self.ws = sh.worksheet(name)
        except gspread.WorksheetNotFound:
            raise RuntimeError(f"Nincs '{name}' nevű munkalap a táblázatban "
                               f"(van: {[w.title for w in sh.worksheets()]})")
        self.headers = headers
        first = [h.strip() for h in self.ws.row_values(1)]
        if not any(first):
            self.ws.append_row(headers, value_input_option="RAW")
        else:
            missing = [h for h in headers if h and h not in first]
            if missing:
                log.warning("Ezek az oszlopok nincsenek a munkalap fejlécében: %s", missing)
            if first[:len(headers)] != headers:
                log.warning("A munkalap oszlopsorrendje eltér a beállítottól.\n  Lap:    %s\n  Config: %s",
                            first[:len(headers)], headers)
        self.dedupe_col = None
        dc = cfg.get("dedupe_column")
        if dc and dc in headers:
            self.dedupe_col = headers.index(dc) + 1
        self._ids, self._ids_at = set(), 0

    def contains(self, value: str) -> bool:
        """Szerepel-e már ez a Gmail azonosító a lapon (5 percig gyorsítótárazva)."""
        if not self.dedupe_col:
            return False
        if time.time() - self._ids_at > 300:
            self._ids = set(v.strip() for v in self.ws.col_values(self.dedupe_col))
            self._ids_at = time.time()
        return value in self._ids

    def append(self, row: list):
        safe = []
        for v in row:
            if isinstance(v, str) and v[:1] in ("=", "@"):
                v = "'" + v  # képlet-befecskendezés ellen
            safe.append(v)
        # USER_ENTERED: úgy kerül be, mintha kézzel gépelték volna (dátum, szám, jelölőnégyzet)
        self.ws.append_row(safe, value_input_option="USER_ENTERED", table_range="A1")
        if self.dedupe_col:
            self._ids.add(str(row[self.dedupe_col - 1]))
