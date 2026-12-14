# PyInstaller build leírás. Futtatás a projekt gyökeréből:  pyinstaller packaging\RendelesAgent.spec
# Eredmény: dist\RendelesAgent\RendelesAgent.exe (egy mappa, minden függőséggel; Python nem kell).
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [("../VERSION", "."), ("../agent/data", "agent/data"), ("../agent/dashboard.html", "agent")], [], []
for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "tokenizers", "av",
            "googleapiclient", "gspread", "anthropic"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h

a = Analysis(["../run_agent.py"], pathex=[".."], datas=datas, binaries=binaries,
             hiddenimports=hiddenimports + ["agent.sinks.google_sheets", "agent.sinks.csv_sink",
                                            "agent.sinks.excel_online", "agent.dashboard", "agent.stats",
                                            "agent.usage_limits"],
             excludes=["tkinter", "matplotlib", "IPython"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RendelesAgent",
          console=True, icon=None)
coll = COLLECT(exe, a.binaries, a.datas, name="RendelesAgent")
