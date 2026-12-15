# PyInstaller build leírás. Futtatás a projekt gyökeréből:  pyinstaller packaging\RendelesAgent.spec
# Eredmény: dist\RendelesAgent\ mappa két programmal (Python nem kell):
#   RendelesAgentHatter.exe - a háttérben, ablak nélkül futó rögzítő (Feladatütemező indítja)
#   RendelesAgent.exe    - ugyanez konzolos változatban (--check, --nevteszt, --atiras, kézi futtatás)
#   RendelesAgentUI.exe  - a kezelőfelület saját ablakban + ikon az óra mellett
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [("../VERSION", "."), ("../agent/data", "agent/data"),
                                  ("../agent/dashboard.html", "agent"), ("rendeles.ico", ".")], [], []
for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "tokenizers", "av",
            "googleapiclient", "gspread", "anthropic"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h

a = Analysis(["../run_agent.py"], pathex=[".."], datas=datas, binaries=binaries,
             hiddenimports=hiddenimports + ["agent.sinks.google_sheets", "agent.sinks.csv_sink",
                                            "agent.sinks.excel_online", "agent.dashboard", "agent.stats",
                                            "agent.usage_limits", "agent.sheet_sync", "agent.customers", "agent.remote", "agent.refine", "agent.edits", "agent.claude_auth", "agent.streets", "agent.learn", "agent.evaluation", "agent.sheet_learn"],
             excludes=["tkinter", "matplotlib", "IPython"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RendelesAgent",
          console=True, icon="rendeles.ico")
# Ugyanez ablak nélkül: ezt indítja a Feladatütemező, így nincs bezárható konzolablak (vezérlés: tálcaikon).
# A konzolos RendelesAgent.exe marad a --check / --nevteszt / --atiras parancsokhoz.
wexe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RendelesAgentHatter",
           console=False, icon="rendeles.ico")

# Kezelőfelület: saját ablak (Microsoft Edge WebView2) + óra melletti ikon
udatas, ubin, uhid = [("../VERSION", "."), ("../agent/dashboard.html", "agent"), ("rendeles.ico", ".")], [], []
for pkg in ("webview", "pystray", "clr_loader", "pythonnet"):
    try:
        d, b, h = collect_all(pkg)
        udatas += d; ubin += b; uhid += h
    except Exception:
        pass
ua = Analysis(["../run_ui.py"], pathex=[".."], datas=udatas, binaries=ubin,
              hiddenimports=uhid + ["agent.desktop", "agent.dashboard", "agent.stats", "agent.usage_limits", "agent.customers", "agent.remote", "agent.edits", "agent.claude_auth", "agent.evaluation", "agent.learn",
                                    "clr", "pystray._win32", "PIL.Image", "yaml"],
              excludes=["tkinter", "matplotlib", "IPython", "faster_whisper", "ctranslate2", "onnxruntime",
                        "googleapiclient", "gspread", "anthropic"])
upyz = PYZ(ua.pure)
uexe = EXE(upyz, ua.scripts, [], exclude_binaries=True, name="RendelesAgentUI",
           console=False, icon="rendeles.ico")

coll = COLLECT(exe, wexe, a.binaries, a.datas, uexe, ua.binaries, ua.datas, name="RendelesAgent")
