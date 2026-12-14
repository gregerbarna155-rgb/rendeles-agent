"""Microsoft 365 / Excel Online alternatíva a Graph API-n keresztül.
[TIPP] Nem tesztelt váz: akkor véglegesítjük, ha Excel Online lesz a cél.
Előfeltétel: a munkafüzetben legyen egy Excel-tábla (Beszúrás > Táblázat) a megadott névvel,
a fejléccel egyező oszlopokkal; Azure-ban regisztrált alkalmazás Files.ReadWrite.All jogosultsággal.
"""
import os

import requests

GRAPH = "https://graph.microsoft.com/v1.0"


class ExcelOnlineSink:
    def __init__(self, cfg, headers):
        import msal
        self.cfg = cfg
        self.app = msal.ConfidentialClientApplication(
            cfg["client_id"], authority=f"https://login.microsoftonline.com/{cfg['tenant_id']}",
            client_credential=os.environ[cfg.get("client_secret_env", "EXCEL_CLIENT_SECRET")])
        self.url = (f"{GRAPH}/users/{cfg['drive_user']}/drive/root:{cfg['file_path']}:"
                    f"/workbook/tables/{cfg['table_name']}/rows")

    def _token(self):
        res = self.app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
        if "access_token" not in res:
            raise RuntimeError(f"Microsoft bejelentkezés sikertelen: {res.get('error_description')}")
        return res["access_token"]

    def append(self, row: list, **_):
        r = requests.post(self.url, headers={"Authorization": f"Bearer {self._token()}"},
                          json={"values": [[str(v) for v in row]]}, timeout=60)
        r.raise_for_status()
