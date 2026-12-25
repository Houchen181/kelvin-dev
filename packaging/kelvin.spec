# PyInstaller recipe for the Kelvin desktop app.
#   pyinstaller packaging/kelvin.spec --noconfirm
# Windows: dist/Kelvin/Kelvin.exe (folder app; the installer wraps it)
# macOS:   dist/Kelvin.app
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
ICONS = ROOT / "packaging" / "icons"
sys.path.insert(0, str(ROOT / "src"))
from labharness._version import __version__  # noqa: E402

# (import name, distribution name, submodule prefixes to leave out)
PACKAGES = [
    ("labharness", "kelvin-lab", ()),
    ("webview", "pywebview", ("webview.platforms.android",)),
    ("uvicorn", "uvicorn", ()),
    ("starlette", "starlette", ()),
    ("mcp", "mcp", ("mcp.cli",)),                  # the CLI needs typer, which Kelvin does not use
    ("websockets", "websockets", ()),              # phones through the Kelvin hub (web/relay.py)
    ("anthropic", "anthropic", ("anthropic._vendor.httpx_aiohttp",)),
    ("openai", "openai", ()),
    ("google.genai", "google-genai", ()),
    ("yaml", "PyYAML", ()),
    ("h5py", "h5py", ()),                          # each run's data file, run.h5 (rundata.py)
    ("scipy", "scipy", ()),                        # run_python's code (sandbox.py): curve_fit and the rest
    # run_python's figures as a paper wants them (the owner, 0.3.63: bundled, as SciPy); its Tk and Qt backends stay
    # out (the sandbox draws with Agg, and the app has no Tk)
    ("matplotlib", "matplotlib", ("matplotlib.backends.backend_tk", "matplotlib.backends._backend_tk",
                                  "matplotlib.backends.backend_qt", "matplotlib.backends.qt_compat",
                                  "matplotlib.tests", "mpl_toolkits.tests")),
    #   (tests are left out by the loop's filter; lmfit stays out: used only when installed)
    ("pyvisa", "PyVISA", ()),                      # real instruments
    ("pyvisa_py", "PyVISA-py", ()),                # loaded by name when no vendor VISA is installed
    ("serial", "pyserial", ()),
    ("usb", "pyusb", ()),                          # USB instruments without a vendor VISA ...
    ("libusb_package", "libusb-package", ()),      # ... through Kelvin's own libusb
    ("psutil", "psutil", ()),                      # network instruments: broadcast on every interface
    ("zeroconf", "zeroconf", ()),                  # network instruments: mDNS (LXI) adverts
    ("ifaddr", "ifaddr", ()),
    ("pypdf", "pypdf", ()),                        # reading instrument manuals
    # no maker's instrument library: Kelvin installs the one an instrument needs, once a person approves (envs.py)
]
if sys.platform == "win32":   # the window's own (pywebview's WebView2 through .NET), which LightField's automation uses
    PACKAGES += [("clr_loader", "clr_loader", ()), ("pythonnet", "pythonnet", ())]
    # the Terminal's shells on a pseudo-console (labharness/web/shells.py): pywinpty's module, and beside it in winpty/
    # the programs and DLLs it starts the pseudo-console with (OpenConsole.exe, conpty.dll, winpty-agent.exe,
    # winpty.dll), which the loop below carries as its files
    PACKAGES += [("winpty", "pywinpty", ())]

datas, binaries, hiddenimports = [], [], []
for package, dist, skip in PACKAGES:
    keep = lambda name, skip=skip: ".tests" not in name and not name.startswith(skip)  # noqa: E731
    try:
        hiddenimports += collect_submodules(package, filter=keep, on_error="ignore")
        datas += collect_data_files(package, excludes=["**/tests/**"])
        binaries += collect_dynamic_libs(package)
    except Exception as e:  # a platform-specific package that is not installed here
        print("skipping", package, e)
        continue
    try:
        datas += copy_metadata(dist)   # so envs.have() sees what the app brings
    except Exception:
        pass
# numpy 2 keeps numpy.core's modules for what older code and an older numpy's pickles name (a QICK board on numpy 1.21
# sends its readings so; extensions built with pybind11 2.11 or older import numpy.core.multiarray). Nothing imports
# them by name, so PyInstaller would leave them out, and the app would fail where Python from source doesn't.
hiddenimports += collect_submodules("numpy.core", on_error="ignore")
if sys.platform == "win32":
    # pywin32's COM side, beside the pywintypes mcp brings: a maker's package in the drivers environment that imports
    # win32com.client as it loads (MultiPyVu does) finds pythoncom313.dll in the app's pywin32_system32, matching the
    # app's pywintypes. The frozen pywintypes looks for it only in the app's own folders, so the environment's pywin32
    # couldn't load, and MultiPyVu called exit() (field report 2026-12-09)
    hiddenimports += ["pythoncom", "win32com", "win32com.client", "win32com.client.dynamic",
                      "win32com.client.gencache", "win32com.client.util", "win32com.server.util"]

# Kelvin's own documentation, which kelvin_help searches (labharness/guide.py)
datas += [(str(ROOT / "docs" / name), "labharness/data/docs") for name in
          ("quickstart.md", "portal.md", "safety.md", "data.md", "instruments.md", "agents.md", "hub.md",
           "governance.md", "students.md", "scripts.md", "safety-details.md")]

# the helper for a maker's library runs as a script, with this app or another Python (labharness/library.py)
datas.append((str(ROOT / "src" / "labharness" / "data" / "bridge" / "kelvin_bridge.py"), "labharness/data/bridge"))
# and so does PICam, for each Princeton Instruments camera, never in Kelvin's own process (labharness/princeton.py)
datas.append((str(ROOT / "src" / "labharness" / "data" / "bridge" / "kelvin_picam.py"), "labharness/data/bridge"))
# run_python's sandbox runs as a script the same way (labharness/sandbox.py)
datas.append((str(ROOT / "src" / "labharness" / "data" / "sandbox" / "kelvin_sandbox.py"), "labharness/data/sandbox"))
# and so does the reader of a lab's LabVIEW files, in a process of its own (labharness/viworker.py)
datas.append((str(ROOT / "src" / "labharness" / "data" / "labview" / "kelvin_labview.py"), "labharness/data/labview"))
# what each LabVIEW call becomes in a Kelvin experiment (labharness/vimap.py), and the translator's rules for the
# model (labharness/vitranslate.py)
datas += [(str(ROOT / "src" / "labharness" / "data" / "labview" / name), "labharness/data/labview")
          for name in ("map.yaml", "translate.md")]
# the stand-in for the lab's instruments while Kelvin runs one of the lab's scripts, and the kelvin module an experiment
# imports (labharness/scriptrun.py)
datas += [(str(ROOT / "src" / "labharness" / "data" / "scriptshim" / name), "labharness/data/scriptshim")
          for name in ("kelvin_shim.py", "kelvin_api.py", "sitecustomize.py")]

a = Analysis(
    [str(ROOT / "packaging" / "kelvin_app.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "PyInstaller",
              # makers' instrument libraries, whatever this computer has installed: Kelvin installs them on demand
              "seabreeze", "pypylon", "pylablib", "nidaqmx", "zhinst", "MultiPyVu", "qick", "Pyro4",
              "pulsestreamer", "spinapi", "TimeTagger", "Swabian", "pandas",
              # the hub draws PDF pages for Kelvins (hub/pdfdraw.py): the app itself never does
              "pypdfium2", "pypdfium2_raw"],
    noarchive=False,
)
# pypylon brings Basler's image-processing plugins (vTools, ~230 MB); Kelvin only grabs frames, so they stay out
UNUSED = ("pylonDataProcessingPlugins", "DataProcessingPluginsB")
a.binaries = [b for b in a.binaries if not any(part in b[0].replace("\\", "/").split("/") for part in UNUSED)]
a.datas = [d for d in a.datas if not any(part in d[0].replace("\\", "/").split("/") for part in UNUSED)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Kelvin",
    console=False,
    icon=str(ICONS / ("kelvin.icns" if sys.platform == "darwin" else "kelvin.ico")),
)
coll = COLLECT(exe, a.binaries, a.datas, name="Kelvin")
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Kelvin.app",
        icon=str(ICONS / "kelvin.icns"),
        bundle_identifier="io.github.houchen181.kelvin",
        version=__version__,
        info_plist={"CFBundleDisplayName": "Kelvin", "NSHighResolutionCapable": True,
                    "LSMinimumSystemVersion": "11.0"},
    )
