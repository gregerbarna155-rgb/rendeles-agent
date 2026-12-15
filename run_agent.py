"""Belépési pont az exe-hez (PyInstaller): RendelesAgent.exe (konzolos) és RendelesAgentHatter.exe (ablak nélkül)."""
import os
import sys

# Ablak nélküli exe-ben nincs stdout/stderr (None): minden print/naplósor a semmibe menjen, ne hibát dobjon.
# A napló a logs mappába íródik (fájl), a vezérlés a tálcaikonról történik.
if sys.stdout is None or sys.stderr is None:
    _null = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stdout or _null
    sys.stderr = sys.stderr or _null

from agent.main import main  # noqa: E402

if __name__ == "__main__":
    main()
