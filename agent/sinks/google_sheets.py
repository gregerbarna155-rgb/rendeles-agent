import logging
import time

log = logging.getLogger(__name__)


def _col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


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
        self._ids, self._ids_at = {}, 0
        # A következő üres sort ezekből az oszlopokból számolja (a jelölőnégyzetes / képletes oszlopok
        # "kitöltöttnek" látszanak, ezért a sima hozzáfűzés a lap aljára írna).
        names = cfg.get("anchor_columns") or ["Dátum", "Ügyfél neve", cfg.get("dedupe_column") or ""]
        self.anchor_cols = [headers.index(n) + 1 for n in names if n and n in headers] or [1]
        # Bizonytalan (ellenőrizendő) sorok háttérszíne; highlight_uncertain: false kikapcsolja
        self.highlight_color = ({"red": 1.0, "green": 0.95, "blue": 0.6}
                                if cfg.get("highlight_uncertain", True) else None)
        # auto: ha a levél sora már létezik (pl. más rendszer írta be), csak az üres celláit tölti ki;
        #       ha nincs ilyen sor, újat ír a lap aljára.  append: mindig új sor.
        self.mode = cfg.get("mode", "auto")
        self.complete_cols = [headers.index(h) for h in cfg.get("complete_when_filled", []) if h in headers]
        # A legutóbb írt sor tényleges tartalma a lapon (oszlopnév -> érték): ehhez hasonlítva derül ki
        # később, mit javítottak kézzel a táblázatban (tanulás a javításokból, agent/sheet_learn.py).
        self.last_written = None

    def _refresh(self, force=False):
        if self.dedupe_col and (force or time.time() - self._ids_at > 300):
            vals = self.ws.col_values(self.dedupe_col)
            self._ids = {v.strip(): i + 1 for i, v in enumerate(vals) if v.strip()}
            self._ids_at = time.time()

    def contains(self, value: str) -> bool:
        """Kész-e már ez a levél a lapon: van sora, és (auto módban) a fő adatai ki vannak töltve."""
        if not self.dedupe_col:
            return False
        self._refresh()
        row = self._ids.get(value)
        if not row:
            return False
        if self.mode == "append" or not self.complete_cols:
            return True
        vals = self.ws.row_values(row)
        return all(i < len(vals) and str(vals[i]).strip() for i in self.complete_cols)

    def _fill_existing(self, row_no: int, row: list):
        import gspread.utils as u
        cur = self.ws.row_values(row_no)
        updates = []
        merged = []
        for i, v in enumerate(row):
            old = cur[i] if i < len(cur) else ""
            if v in ("", None) or str(old).strip():
                merged.append(old)  # meglévő adatot soha nem ír felül
                continue
            merged.append(v)
            updates.append({"range": u.rowcol_to_a1(row_no, i + 1), "values": [[v]]})
        self.last_written = dict(zip(self.headers, merged))
        if updates:
            self.ws.batch_update(updates, value_input_option="USER_ENTERED")
        log.info("Meglévő sor (%d.) kiegészítve, %d cella", row_no, len(updates))

    def append(self, row: list, highlight: bool = False):
        self.last_written = None
        safe = []
        for v in row:
            if isinstance(v, str) and v[:1] in ("=", "@"):
                v = "'" + v  # képlet-befecskendezés ellen
            safe.append(v)
        if self.dedupe_col and self.mode == "auto":
            self._refresh(force=True)
            existing = self._ids.get(str(row[self.dedupe_col - 1]))
            if existing:
                return self._fill_existing(existing, safe)
        # USER_ENTERED: úgy kerül be, mintha kézzel gépelték volna (dátum, szám, jelölőnégyzet)
        n = max(len(self.ws.col_values(c)) for c in self.anchor_cols) + 1
        if n <= self.ws.row_count:
            rng = f"A{n}:{_col_letter(len(safe))}{n}"
            self.ws.update(range_name=rng, values=[safe], value_input_option="USER_ENTERED")
        else:
            resp = self.ws.append_row(safe, value_input_option="USER_ENTERED", table_range="A1")
            rng = resp["updates"]["updatedRange"].split("!")[-1]
        self.last_written = dict(zip(self.headers, safe))
        self._ids_at = 0  # következő ellenőrzéskor újraolvassa
        if highlight and self.highlight_color:
            try:
                self.ws.format(rng, {"backgroundColor": self.highlight_color})
            except Exception as e:  # a színezés hibája ne akassza meg a rögzítést
                log.warning("Sor színezése nem sikerült: %s", e)
