"""Rendelésrögzítő asztali program: saját ablak (böngésző nélkül) + ikon az óra mellett (tálca értesítési terület).

RendelesAgentUI.exe          ablak megnyitása
RendelesAgentUI.exe --tray   csak az óra melletti ikon (bejelentkezéskor így indul), ablak kattintásra

Az adatokat a háttérben futó agent (RendelesAgent.exe) szolgálja ki a http://localhost:8765 címen; ha az agent
nem fut, ez a program maga mutatja a korábbi adatokat. Az ablak bezárása csak elrejti (az óra melletti ikonról
újra megnyitható); a "Kilépés" a felületet zárja be, a rendelésrögzítés a háttérben tovább fut.
"""
import argparse
import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent.parent)
LOCK_PORT = 8766  # egyszerre csak egy felület fusson; a második csak "előhozza" az elsőt
log = logging.getLogger("felulet")
TITLE = "Rendelésrögzítő"


def _icon_path():
    for base in (ROOT, Path(getattr(sys, "_MEIPASS", ROOT))):
        for p in (base / "rendeles.ico", base / "packaging" / "rendeles.ico"):
            if p.exists():
                return p
    return None


def _cfg():
    try:
        import yaml
        with open(ROOT / "config.yaml", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:  # noqa: BLE001
        return {}


def _api(port, path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 headers={"X-Rendeles": "1", "Host": f"localhost:{port}"})
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


class App:
    def __init__(self, port, start_hidden):
        self.port = port
        self.url = f"http://localhost:{port}"
        self.window = None
        self.tray = None
        self.visible = not start_hidden
        self.quitting = False
        self.status = {}

    # ---------- adatforrás ----------
    def ensure_server(self):
        """Ha az agent fut, az ő felületét használjuk; ha nem, itt indítunk egy csak-megtekintő kiszolgálót."""
        from . import dashboard
        for _ in range(6):
            if dashboard.is_running(self.port):
                return
            time.sleep(1)
        try:
            from .stats import STATS
            cfg = _cfg()
            os.chdir(ROOT)
            STATS.mode = "csak_felulet"
            STATS.open((cfg.get("runtime") or {}).get("state_db", "data/state.sqlite"), cfg)
            from . import remote
            remote.configure(cfg, ROOT)  # az ügyfél-link akkor is működjön, ha a feldolgozó nem fut
            dashboard.start(self.port, ROOT)
            log.info("Az agent nem fut: csak-megtekintő kiszolgáló indult")
        except Exception as e:  # noqa: BLE001
            log.exception("Kiszolgáló indítása sikertelen: %s", e)

    # ---------- ablak ----------
    def show(self):
        self.visible = True
        if self.window is not None:
            try:
                self.window.show()
                self.window.restore()
            except Exception:  # noqa: BLE001
                pass
        else:
            webbrowser.open(self.url)

    def hide(self):
        self.visible = False
        if self.window is not None:
            try:
                self.window.hide()
            except Exception:  # noqa: BLE001
                pass

    def on_closing(self):
        if self.quitting:
            return True
        # bezárás helyett elrejtés (külön szálon, hogy ne akadjon össze az ablak eseménykezelésével)
        threading.Thread(target=self.hide, daemon=True).start()
        if self.tray and not getattr(self, "_told", False):
            self._told = True
            try:
                self.tray.notify("A rendelésrögzítés a háttérben tovább fut. Az óra melletti ikonnal "
                                 "újra megnyithatod.", TITLE)
            except Exception:  # noqa: BLE001
                pass
        return False

    def quit(self):
        self.quitting = True
        try:
            if self.tray:
                self.tray.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    # ---------- óra melletti ikon ----------
    def _poll_status(self):
        while not self.quitting:
            try:
                s = _api(self.port, "/api/status")
                live = s.get("live", {})
                self.status = live
                today = (s.get("summary") or {}).get("ma", {})
                if live.get("mode") != "agent":
                    tip = "az agent nem fut"
                elif live.get("paused"):
                    tip = "szüneteltetve"
                elif live.get("current"):
                    tip = "feldolgozás: " + (live["current"].get("name") or "hívás")
                else:
                    tip = "fut"
                tip = f"{TITLE} – {tip}\nMa: {today.get('ok', 0)} hívás, {today.get('kerte', 0)} rendelés"
                if live.get("queue"):
                    tip += f", {live['queue']} vár"
                if self.tray:
                    self.tray.title = tip[:127]
                    self.tray.update_menu()
            except Exception:  # noqa: BLE001
                self.status = {}
                if self.tray:
                    self.tray.title = f"{TITLE} – nem érem el az agentet"
            time.sleep(5)

    def _action(self, path, msg):
        try:
            _api(self.port, path, "POST")
            if self.tray:
                self.tray.notify(msg, TITLE)
        except Exception as e:  # noqa: BLE001
            if self.tray:
                self.tray.notify(f"Nem sikerült: {e}", TITLE)

    def start_tray(self):
        try:
            import pystray
            from PIL import Image
        except Exception as e:  # noqa: BLE001
            log.warning("Óra melletti ikon nem elérhető: %s", e)
            return
        ico = _icon_path()
        img = Image.open(ico) if ico else Image.new("RGB", (64, 64), (37, 99, 235))
        paused = lambda item: bool(self.status.get("paused"))  # noqa: E731
        agent_on = lambda item: self.status.get("mode") == "agent"  # noqa: E731
        menu = pystray.Menu(
            pystray.MenuItem("Megnyitás", lambda: self.show(), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Szünet", lambda: self._action("/api/pause", "Szüneteltetve (a mostani hívást befejezi)"),
                             visible=lambda i: not paused(i), enabled=agent_on),
            pystray.MenuItem("Folytatás", lambda: self._action("/api/resume", "Folytatás"),
                             visible=paused, enabled=agent_on),
            pystray.MenuItem("Ellenőrzés most", lambda: self._action("/api/poll", "Gmail ellenőrzése most…"),
                             enabled=agent_on),
            pystray.MenuItem("Táblázat megnyitása", lambda: self._open_sheet()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Kilépés a felületből (a rögzítés tovább fut)", lambda: self.quit()),
        )
        self.tray = pystray.Icon("RendelesAgent", img, TITLE, menu)
        self.tray.run_detached()
        threading.Thread(target=self._poll_status, daemon=True).start()

    def _open_sheet(self):
        try:
            info = _api(self.port, "/api/status").get("info", {})
            if info.get("sheet_url"):
                webbrowser.open(info["sheet_url"])
        except Exception:  # noqa: BLE001
            pass

    # ---------- egy példány ----------
    def listen_for_show(self, sock):
        """A második elindított felület ide szól, hogy ez az ablak jöjjön elő."""
        while True:
            try:
                conn, _ = sock.accept()
                conn.close()
                self.show()
            except Exception:  # noqa: BLE001
                time.sleep(1)

    def run(self):
        self.ensure_server()
        self.start_tray()
        try:
            import webview
        except Exception as e:  # noqa: BLE001
            log.warning("Saját ablak nem elérhető (%s), böngészőben nyitom meg", e)
            if self.visible:
                webbrowser.open(self.url)
            while not self.quitting:
                time.sleep(3600)
            return
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True  # "Letöltés (Excel)" gomb
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # Google táblázat a böngészőben
        except Exception:  # noqa: BLE001
            pass
        self.window = webview.create_window(TITLE, self.url, width=1360, height=900, min_size=(900, 600),
                                            hidden=not self.visible, background_color="#f4f6f9")
        self.window.events.closing += self.on_closing
        ico = _icon_path()
        storage = ROOT / "data" / "felulet"
        try:
            webview.start(private_mode=False, storage_path=str(storage), icon=str(ico) if ico else None)
        except Exception as e:  # noqa: BLE001
            # pl. hiányzik a Microsoft Edge WebView2 futtatókörnyezet
            log.exception("Saját ablak hiba (%s), böngészőben nyitom meg", e)
            self.window = None
            if self.visible:
                webbrowser.open(self.url)
            while not self.quitting:
                time.sleep(3600)
        self.quit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tray", action="store_true", help="csak az óra melletti ikon, ablak nélkül")
    args = ap.parse_args()
    (ROOT / "logs").mkdir(exist_ok=True)
    h = RotatingFileHandler(ROOT / "logs" / "felulet.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.INFO)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
        sock.listen(5)
    except OSError:
        # már fut egy felület: ha ablakot kértek, hozza elő azt
        if not args.tray:
            try:
                socket.create_connection(("127.0.0.1", LOCK_PORT), timeout=2).close()
            except OSError:
                pass
        return
    port = int((_cfg().get("dashboard") or {}).get("port", 8765))
    app = App(port, start_hidden=args.tray)
    threading.Thread(target=app.listen_for_show, args=(sock,), daemon=True).start()
    app.run()


if __name__ == "__main__":
    main()
