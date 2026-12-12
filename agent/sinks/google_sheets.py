import logging

log = logging.getLogger(__name__)


class GoogleSheetsSink:
    def __init__(self, cfg, headers):
        import gspread
        gc = gspread.service_account(filename=cfg["service_account_file"])
        sh = gc.open_by_key(cfg["spreadsheet_id"])
        name = cfg.get("worksheet", "Rendelések")
        try:
            self.ws = sh.worksheet(name)
        except gspread.WorksheetNotFound:
            self.ws = sh.add_worksheet(title=name, rows=1000, cols=max(26, len(headers)))
        first = self.ws.row_values(1)
        if not first:
            self.ws.append_row(headers, value_input_option="RAW")
            self.ws.freeze(rows=1)
        elif first != headers:
            log.warning("A táblázat fejléce eltér a beállított mezőktől. Meglévő: %s", first)

    def append(self, row: list):
        # RAW: a telefonszám (+36...) és irányítószám szövegként marad, nem alakítja számmá/képletté
        self.ws.append_row([str(v) for v in row], value_input_option="RAW")
