"""Kimenetek: bármelyik cserélhető a config.yaml output.type beállításával."""


def make_sink(cfg: dict, headers: list):
    t = cfg.get("type", "google_sheets")
    if t == "google_sheets":
        from .google_sheets import GoogleSheetsSink
        return GoogleSheetsSink(cfg["google_sheets"], headers)
    if t == "excel_online":
        from .excel_online import ExcelOnlineSink
        return ExcelOnlineSink(cfg["excel_online"], headers)
    if t == "csv":
        from .csv_sink import CsvSink
        return CsvSink(cfg["csv"], headers)
    raise ValueError(f"Ismeretlen output.type: {t}")
