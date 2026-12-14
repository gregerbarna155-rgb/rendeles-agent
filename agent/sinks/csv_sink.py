import csv
from pathlib import Path


class CsvSink:
    def __init__(self, cfg, headers):
        self.path = Path(cfg.get("path", "data/rendelesek.csv"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.headers = headers
        if not self.path.exists():
            with open(self.path, "w", newline="", encoding="utf-8-sig") as f:  # Excel-barát UTF-8
                csv.writer(f, delimiter=";").writerow(headers)

    def append(self, row: list, **_):
        with open(self.path, "a", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerow(row)
