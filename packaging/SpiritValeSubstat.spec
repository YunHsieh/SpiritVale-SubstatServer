# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — build on Windows with:  pyinstaller packaging/SpiritValeSubstat.spec

One-folder (not one-file) on purpose: one-file unpacks to a temp dir on every
launch, which is slow and trips antivirus heuristics far more often.  A folder
the player can see is also easier to trust and to delete.
"""

from pathlib import Path

project = Path(SPECPATH).parent

a = Analysis(
    [str(project / "src" / "spiritvale" / "launcher.py")],
    pathex=[str(project / "src")],
    binaries=[],
    datas=[
        (str(project / "src" / "spiritvale" / "web"), "spiritvale/web"),
        (str(project / "data" / "class_weights.yaml"), "data"),
        (str(project / "data" / "potential_pools.yaml"), "data"),
        (str(project / "data" / "game_mechanics.yaml"), "data"),
        (str(project / "data" / "npc_prices.json"), "data"),
    ],
    hiddenimports=[
        # uvicorn resolves these by string at runtime, so PyInstaller's static
        # analysis cannot see them
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "spiritvale.api.app",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pytest", "IPython"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SpiritValeSubstat",
    console=True,          # players need to see the URL and any error
    disable_windowed_traceback=False,
    upx=False,             # UPX-packed exes get flagged by antivirus
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="SpiritValeSubstat",
)
