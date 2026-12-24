"""Kelvin's sandbox for run_python, started by labharness/sandbox.py as a process of its own: it runs one piece of
Python on runs' data, in a scratch folder.

argv: this file, then the job (JSON): code (the code's file), scratch (its folder), runs ({run id: {folder, h5 or npz}}),
path (Kelvin's import path), result (where to say how it went).

Before the code runs, this loads what it may use (NumPy, h5py, SciPy and its fitting, signal and statistics parts,
and Matplotlib with its Agg backend, which the app brings: loaded here, so code imports them under the hook; lmfit if
installed; Kelvin's own plotting), makes
h5py open files outside the scratch folder read-only, and adds an audit hook (PEP 578) that refuses
writing outside the scratch folder, reading outside it, the runs and Python's own files, the network, programs,
native libraries, the registry and instrument packages. sandbox.py says what that does and doesn't stop.

In the code: runs (run id -> its data), run (the first), load_run(id), plot(...) for a figure without Matplotlib,
save_figure(...) for a Matplotlib one, np (NumPy), and scratch (the folder)."""
import json
import linecache
import os
import sys
import traceback

DENIED_IMPORTS = ("pyvisa", "pyvisa_py", "serial", "usb", "libusb_package", "libusb1", "nidaqmx", "zhinst",
                  "MultiPyVu", "pypylon", "seabreeze", "pylablib", "TimeTagger", "Swabian", "pulsestreamer", "spinapi",
                  "qick", "Pyro4", "cffi", "_cffi_backend", "win32api", "win32com", "pythoncom", "pywintypes", "clr",
                  "pythonnet", "_overlapped", "asyncio.windows_events", "asyncio.windows_utils", "labharness.gate", "labharness.lab", "labharness.instrument", "labharness.adapters",
                  "labharness.drivers", "labharness.engine", "labharness.agent", "labharness.web",
                  "labharness.library", "labharness.envs", "labharness.screen", "labharness.desktop")
DENIED_EVENTS = ("socket.", "subprocess.", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork",
                 "os.forkpty", "os.startfile", "os.kill", "os.killpg", "os.chdir", "os.fchdir", "os.add_dll_directory",
                 "ctypes.", "_winapi.", "winreg.", "msvcrt.", "pty.", "urllib.", "http.client.", "ftplib.",
                 "smtplib.", "poplib.", "imaplib.", "nntplib.", "telnetlib.", "webbrowser.", "sys.addaudithook",
                 "sys.settrace", "sys.setprofile", "sys._current_frames", "sys._current_exceptions", "gc.get_objects",
                 "gc.get_referrers", "gc.get_referents", "signal.pthread_kill", "_posixsubprocess.")
# events that change the file system: the positions of their paths (all must be in the scratch folder)
WRITES = {"os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.rename": (0, 1), "os.link": (0, 1),
          "os.symlink": (0, 1), "os.chmod": (0,), "os.chown": (0,), "os.utime": (0,), "os.truncate": (0,),
          "os.chflags": (0,), "os.lchflags": (0,), "os.lchmod": (0,), "os.lchown": (0,), "os.mkfifo": (0,),
          "os.mknod": (0,), "os.removexattr": (0,), "os.setxattr": (0,), "shutil.rmtree": (0,),
          "shutil.copyfile": (1,), "shutil.copymode": (1,), "shutil.copystat": (1,), "shutil.copytree": (1,),
          "shutil.move": (0, 1), "shutil.chown": (0,), "shutil.make_archive": (0,), "shutil.unpack_archive": (1,),
          "tempfile.mkstemp": (0,), "tempfile.mkdtemp": (0,), "sqlite3.connect": (0,)}
LISTS = {"os.listdir": (0,), "os.scandir": (0,), "os.listdrives": (), "os.listvolumes": (), "os.listmounts": (0,)}
# an open that writes: a file opened to be deleted when it is closed (O_TEMPORARY) is a write too, as one the code may
# only read was gone (a fenced script run, labharness/data/scriptshim/kelvin_shim.py, shares this and the lists above)
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC | getattr(os, "O_EXCL", 0) | \
    getattr(os, "O_TEMPORARY", 0) | getattr(os, "O_SHORT_LIVED", 0)


def sqlite_file(database, _isinstance=isinstance, _str=str, _bytes=bytes, _fspath=os.fspath, _any=any,
                _all=all, _len=len, _int=int, _bytearray=bytearray, _nt=os.name == "nt"):
    """The file sqlite3.connect(database) opens, for a write check: a plain path as it is; a URI filename ("file:...",
    which sqlite reads as one with uri=True) its path, percent-decoded (file:///C:/x.db is C:/x.db); None for a
    database in memory (":memory:", mode=memory, an empty path: sqlite's own temporary one). The audit event gives the
    database as written, never whether uri=True, so both readings are checked: a URI's file once got past the fence,
    read as a name inside the run's folder (0.3.62's follow-up, L18). As sqlite3.connect takes it: str, bytes or a
    path object (bytes went unread in run_python's check: review of 0.3.63); anything else as it is. Bound into the
    hooks as they are made, and what it uses bound here (default arguments), as theirs is."""
    if not _isinstance(database, (_str, _bytes)):
        try:
            database = _fspath(database)
        except TypeError:
            return database
    if _isinstance(database, _bytes):
        database = database.decode("utf-8", "surrogateescape")
    if database in ("", ":memory:"):
        return None
    if database[:5].lower() != "file:":
        return database
    path, _, query = database[5:].partition("?")
    path = path.partition("#")[0]
    if _any(p.split("=", 1)[0].lower() == "mode" and p.split("=", 1)[-1].lower() == "memory"
            for p in query.partition("#")[0].split("&")):
        return None
    if path.startswith("//"):   # an authority: sqlite takes only none or localhost; any other is checked as written
        authority, slash, rest = path[2:].partition("/")
        if authority.lower() not in ("", "localhost"):
            return database
        path = slash + rest
    out, k = _bytearray(), 0
    raw = path.encode("utf-8", "surrogateescape")
    while k < _len(raw):   # %XX, as sqlite decodes it (no urllib: the hook binds nothing that may be patched)
        hexes = raw[k + 1:k + 3]
        if raw[k:k + 1] == b"%" and _len(hexes) == 2 and _all(c in b"0123456789abcdefABCDEF" for c in hexes):
            out.append(_int(hexes, 16))
            k += 3
        else:
            out.append(raw[k])
            k += 1
    path = out.decode("utf-8", "surrogateescape")
    if _nt and _len(path) > 2 and path[0] in "/\\" and path[2] == ":":   # /C:/x.db is C:/x.db
        path = path[1:]
    if path in ("", ":memory:"):
        return None
    return path


# sqlite's codes for what a statement does (sqlite3.SQLITE_ATTACH, SQLITE_PRAGMA) and an authorizer's answers, as
# numbers: nothing here loads sqlite3
_SQLITE_ATTACH, _SQLITE_PRAGMA, _SQLITE_OK, _SQLITE_DENY = 24, 19, 0, 1
# the pragmas naming a folder sqlite writes files in: its temporary files', and on Windows its databases'
_SQLITE_DIRS = ("temp_store_directory", "data_store_directory")
SQLITE_UNNAMED = ("attaching a database whose file is named only as the statement runs (ATTACH ?), which can't be "
                  "checked: name the file in the statement's own text")


def sqlite_authorizer(write, refuse, said=None, _sqlite=sqlite_file, _isinstance=isinstance, _str=str,
                      _Exception=Exception, _attach=_SQLITE_ATTACH, _pragma=_SQLITE_PRAGMA, _ok=_SQLITE_OK,
                      _deny=_SQLITE_DENY, _dirs=_SQLITE_DIRS, _unnamed=SQLITE_UNNAMED):
    """An authorizer for a sqlite3 connection (Connection.set_authorizer) that puts each file a statement itself makes
    SQLite write to the write check, as sqlite3.connect's own file is: an ATTACH's (VACUUM INTO attaches its file so
    too), both readings of its name (sqlite_file), and the folder a pragma sends its files to. write(path) raises when
    the check refuses it; an ATTACH whose file is named only as it runs (a bound parameter, an expression) can't be
    checked, as sqlite then gives no name, and is refused (refuse(what)). Either way the statement is denied ("not
    authorized"), and said(error) hears why. An ATTACH of a file outside a fenced run's folders was written unseen
    (review of 0.3.63)."""
    def authorizer(action, arg1, arg2, dbname, source):
        try:
            if action == _attach:
                if arg1 is None:
                    refuse(_unnamed)
                    return _deny
                if arg1 not in ("", ":memory:"):   # sqlite's own temporary database, or one in memory: no file
                    write(arg1)
                    file = _sqlite(arg1)
                    if file is not None and file != arg1:   # a URI's own file too: whether it is one, only the
                        write(file)                          # connection knows
            elif action == _pragma and _isinstance(arg1, _str) and arg1.lower() in _dirs and arg2:
                write(arg2)
        except _Exception as e:   # refused: the statement isn't run
            if said is not None:
                try:
                    said(e)
                except _Exception:
                    pass
            return _deny
        return _ok
    return authorizer


def _watch_connect(watch):
    """Each connection sqlite3.connect makes, given to watch as it is made (its authorizer set: sqlite_authorizer). The
    sqlite3.connect/handle audit event comes before a connection can take one ("Base Connection.__init__ not called"),
    so a connection made past connect, sqlite3.Connection(...) itself, isn't watched."""
    try:
        import sqlite3
        import sqlite3.dbapi2 as dbapi
    except Exception:   # no sqlite3 in this Python: nothing to watch
        return
    real = sqlite3.connect

    def connect(*args, **kwargs):
        conn = real(*args, **kwargs)
        watch(conn)
        return conn
    sqlite3.connect = dbapi.connect = connect


def _low_integrity():
    """This process at Windows' low integrity level, once what it uses is loaded: from then on the operating system
    itself refuses it any write or delete outside its own folder (Kelvin labels that one low), whatever the code does
    natively (h5py's C code, a library the audit hook can't see), as Chromium's sandbox lowers its renderers. Reading
    stays as the person may. None when done; else why not, in words."""
    if os.name != "nt":
        return "not Windows: the audit hook alone"
    try:
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
        advapi32.GetLengthSid.restype = wintypes.DWORD
        advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        class SidAndAttributes(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

        class TokenMandatoryLabel(ctypes.Structure):
            _fields_ = [("Label", SidAndAttributes)]
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0080 | 0x0008, ctypes.byref(token)):
            return "its token could not be opened (%d)" % ctypes.get_last_error()
        sid = ctypes.c_void_p()
        try:
            if not advapi32.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)):   # the low mandatory level
                return "the low level's SID could not be made (%d)" % ctypes.get_last_error()
            label = TokenMandatoryLabel(SidAndAttributes(sid, 0x20))   # SE_GROUP_INTEGRITY
            size = ctypes.sizeof(label) + advapi32.GetLengthSid(sid)
            if not advapi32.SetTokenInformation(token, 25, ctypes.byref(label), size):   # TokenIntegrityLevel
                return "its integrity level could not be lowered (%d)" % ctypes.get_last_error()
        finally:
            if sid:
                kernel32.LocalFree(sid)
            kernel32.CloseHandle(token)
        return None
    except Exception as e:   # the code still runs, under the audit hook alone
        return "%s: %s" % (type(e).__name__, e)


def quiet_platform():
    """For a fenced script run (kelvin_shim.py), which shares this module: platform's helper programs, run where the
    fence refuses programs. h5py's import asks platform.uname() and its processor: on Linux platform runs uname -p
    for that (CI, 0.3.62), and on Windows, when WMI doesn't answer in time (a busy machine), cmd /c ver for the
    version. The script went on, but its run said "its process refused: subprocess.Popen" (or msvcrt.get_osfhandle).
    Here platform starts none of them (uname, file, ver) and answers as it does when they say nothing: Windows'
    version from Python itself (sys.getwindowsversion), the processor blank, the architecture from Python's own build.
    (run_python's code runs on: its hook refuses quietly, and platform carries on the same way.)"""
    try:
        import platform
    except Exception:
        return
    if hasattr(platform, "_syscmd_ver"):
        def _syscmd_ver(system="", release="", version="", supported_platforms=None):
            return system, release, version
        platform._syscmd_ver = _syscmd_ver
    if hasattr(platform, "_syscmd_uname"):   # Python 3.8's uname -p
        def _syscmd_uname(option, default=""):
            return default
        platform._syscmd_uname = _syscmd_uname
    if hasattr(platform, "_syscmd_file"):
        def _syscmd_file(target, default=""):
            return default
        platform._syscmd_file = _syscmd_file
    processor = getattr(platform, "_Processor", None)
    if processor is not None and hasattr(processor, "from_subprocess"):
        processor.from_subprocess = staticmethod(lambda: None)


def _preload():
    """What the code may use, loaded before the hook (later loads may need what the hook refuses)."""
    have = {}
    for name in ("numpy", "h5py", "scipy", "lmfit", "matplotlib"):
        try:
            mod = __import__(name)
            have[name] = str(getattr(mod, "__version__", "")) or "yes"
        except Exception:
            have[name] = None
    if have["scipy"]:
        for sub in ("optimize", "signal", "special", "interpolate", "ndimage", "integrate", "stats", "fft", "linalg"):
            try:
                __import__("scipy." + sub)
            except Exception:
                pass
    if have["matplotlib"]:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot  # noqa: F401
        except Exception:
            have["matplotlib"] = None
    try:
        import labharness.plotting  # noqa: F401  Kelvin's own figures, for plot()
        import labharness.fitting  # noqa: F401
    except Exception:
        pass
    for name in ("csv", "statistics", "decimal", "fractions", "itertools", "collections", "datetime", "re", "math",
                 "random", "textwrap", "string", "dataclasses", "typing", "pprint", "copy", "bisect", "heapq",
                 "functools", "operator", "io", "zipfile", "gzip", "base64", "struct"):
        try:
            __import__(name)
        except Exception:
            pass
    return have


def _canon_factory(scratch):
    """A path's full, case-folded form, with C functions bound now (code that patches os.path can't change it)."""
    if os.name == "nt":
        import nt
        full, fold, sep = nt._getfullpathname, str.lower, "\\"
    else:
        try:
            import posix
            norm = posix._path_normpath
        except AttributeError:
            norm = os.path.normpath

        def full(p, _norm=norm, _cwd=scratch, _sw=str.startswith):
            return _norm(p if _sw(p, "/") else _cwd + "/" + p)
        fold, sep = str, "/"
    return full, fold, sep


def _roots(paths, full, fold):
    out = []
    for p in paths:
        try:
            p = os.fspath(p)
            out.append(fold(full(p)).rstrip("\\/"))
            if os.name == "nt":   # the long form too (C:\Users\HOUCHE~1 is C:\Users\Houchen Li)
                import nt
                long = nt._getfinalpathname(p) if os.path.exists(p) else p
                out.append(fold(long[4:] if long.startswith("\\\\?\\") else long).rstrip("\\/"))
        except (OSError, TypeError, ValueError):
            continue
    return tuple(sorted(set(r for r in out if r)))


def _install_hook(scratch, reads):
    """The audit hook. Everything it uses is bound as a default argument now: it reads no global name, so code that
    rebinds modules' names (or this module's) changes nothing it decides."""
    full, fold, sep = _canon_factory(scratch)
    writable = _roots([scratch], full, fold)
    readable = _roots(list(reads) + [scratch], full, fold)
    write_flags = WRITE_FLAGS   # O_TEMPORARY too: a file opened to be deleted when it is closed is a write

    def write(path, _audit=sys.audit):   # a file sqlite writes, put to this hook's write check as an open's
        _audit("open", path, "w", 0)

    def refuse(what, _PE=PermissionError):
        raise _PE("run_python can't do this here: %s" % what)

    def said(e, _sys=sys):   # sqlite says only "not authorized": the reason, where the code's output goes
        _sys.stderr.write("sqlite refused: %s\n" % e)
    auth = sqlite_authorizer(write, refuse, said)   # each connection's statements: what they make sqlite write

    def hook(event, args, _sw=str.startswith, _fspath=os.fspath, _isinstance=isinstance, _str=str, _bytes=bytes,
             _int=int, _decode=bytes.decode, _full=full, _fold=fold, _sep=sep, _w=writable, _r=readable,
             _denied=DENIED_EVENTS, _imports=DENIED_IMPORTS, _writes=WRITES, _lists=LISTS, _flags=write_flags,
             _PE=PermissionError, _len=len, _range=range, _scratch=scratch, _sqlite=sqlite_file):
        if event == "import":
            name = args[0] if args else ""
            if _isinstance(name, _str):
                for d in _imports:
                    if name == d or _sw(name, d + "."):
                        raise _PE("run_python can't import %s: it reaches instruments, programs or the network. "
                                  "Kelvin's own tools work the lab" % name)
            return
        if event == "open" or event in _writes or event in _lists:
            if event == "open":
                path = args[0] if args else None
                mode, flags = (args[1] if _len(args) > 1 else None), (args[2] if _len(args) > 2 else 0)
                writing = (_isinstance(mode, _str) and ("w" in mode or "a" in mode or "x" in mode or "+" in mode)) \
                    or (_isinstance(flags, _int) and flags & _flags)
                spots = ((path, writing),)
            elif event in _writes:
                spots = tuple((args[i], True) for i in _writes[event] if i < _len(args))
                if event == "sqlite3.connect" and spots:   # str, bytes or a path object, as sqlite3 takes it
                    file = _sqlite(spots[0][0])   # a URI filename's own file, checked too (sqlite_file)
                    if file is not None and file != spots[0][0]:
                        spots = spots + ((file, True),)
            else:
                if not _lists[event]:   # the computer's drives
                    raise _PE("run_python sees only its own folder and the runs it was given")
                spots = tuple((args[i], False) for i in _lists[event] if i < _len(args))
            for path, writing in spots:
                if path is None:
                    continue   # the working folder (os.listdir()), or no file at all
                if _isinstance(path, _int):
                    continue   # a file already opened, so already checked
                try:
                    p = _fspath(path)
                except TypeError:
                    continue
                if _isinstance(p, _bytes):
                    p = _decode(p, "utf-8", "surrogateescape")
                if event == "sqlite3.connect" and p == ":memory:":
                    continue
                try:
                    p = _fold(_full(p))
                except (OSError, ValueError, TypeError):
                    raise _PE("run_python: %r is not a path it may use" % (path,))
                roots = _w if writing else _r
                ok = False
                for r in roots:
                    if p == r or _sw(p, r + _sep):
                        ok = True
                        break
                if not ok:
                    if writing:
                        raise _PE("run_python writes only in its own folder (%s), not %s" % (_scratch, path))
                    raise _PE("run_python reads only its own folder, the runs it was given and Python's own files, "
                              "not %s" % (path,))
            return
        for d in _denied:
            if _sw(event, d):
                raise _PE("run_python can't do this here (%s): no network, programs, native libraries or system "
                          "settings, only computing on the runs' data" % event)
    _watch_connect(lambda conn, _auth=auth: conn.set_authorizer(_auth))
    sys.addaudithook(hook)


def _guard_h5py(scratch, runs):
    """h5py opens files with HDF5's own C code, which the audit hook doesn't see: a file outside the scratch folder
    opens read-only, and only a run's run.h5 (and derived.h5) or a file in the scratch folder opens at all."""
    try:
        import h5py.h5f as h5f
    except ImportError:
        return
    full, fold, sep = _canon_factory(scratch)
    mine = _roots([scratch], full, fold)
    theirs = tuple(sorted(set(fold(full(r[k])) for r in runs.values() for k in ("h5", "derived") if r.get(k))))
    open_, create, rdonly = h5f.open, h5f.create, h5f.ACC_RDONLY
    reading = (rdonly, rdonly | getattr(h5f, "ACC_SWMR_READ", 0))

    def inside(name):
        p = fold(full(os.fsdecode(name)))
        return any(p == r or p.startswith(r + sep) for r in mine), p in theirs

    def guarded_open(name, flags=rdonly, *a, **k):
        own, run = inside(name)
        if not own and (flags not in reading or not run):
            raise PermissionError("run_python opens a run's run.h5 and derived.h5 read-only, and other files only "
                                  "in its own folder: not %s" % os.fsdecode(name))
        return open_(name, flags, *a, **k)

    def guarded_create(name, *a, **k):
        if not inside(name)[0]:
            raise PermissionError("run_python writes only in its own folder, not %s" % os.fsdecode(name))
        return create(name, *a, **k)
    h5f.open, h5f.create = guarded_open, guarded_create
    # a dataset whose bytes live in another file (external storage), and a link into another file: HDF5 opens those
    # itself, past every check (one read a settings file with a key in it, and rewrote a lab config's limits to
    # +-210 V; a link read and changed a run the code was not given). None is made, opened or followed
    try:
        import h5py.h5d as h5d
        import h5py.h5l as h5l
        import h5py.h5o as h5o
    except ImportError:
        return
    why = ("run_python keeps an HDF5 file's data inside it: external storage, and links into other files, would "
           "reach files it may not")
    d_create, d_open, o_open, external = h5d.create, h5d.open, h5o.open, h5l.TYPE_EXTERNAL

    def guarded_d_create(*a, **k):
        dcpl = k.get("dcpl", a[4] if len(a) > 4 else None)
        if dcpl is not None and dcpl.get_external_count() > 0:
            raise PermissionError(why)
        return d_create(*a, **k)

    def walked(loc, name):
        """Each link on the way to name, looked at before HDF5 follows it."""
        path = name if isinstance(name, bytes) else str(name).encode("utf-8")
        parts = [p for p in path.split(b"/") if p and p != b"."]
        here = o_open(loc, b"/") if path.startswith(b"/") else loc
        for i, part in enumerate(parts):
            try:
                kind = here.links.get_info(part).type
            except Exception:   # not there (or not a group): HDF5's own open says so
                return
            if kind == external:
                raise PermissionError(why)
            if i < len(parts) - 1:
                here = o_open(here, part)

    def guarded_o_open(loc, name, *a, **k):
        walked(loc, name)
        return o_open(loc, name, *a, **k)

    def guarded_d_open(loc, name, *a, **k):
        walked(loc, name)
        ds = d_open(loc, name, *a, **k)
        if ds.get_create_plist().get_external_count() > 0:   # a file made by hand with one in it
            raise PermissionError(why)
        return ds
    h5d.create, h5d.open, h5o.open = guarded_d_create, guarded_d_open, guarded_o_open


def _value(v):
    """An attribute as kept: lists and dicts were written as JSON text."""
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    if isinstance(v, str) and v[:1] in ("[", "{"):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v.item() if hasattr(v, "item") else v


def _columns(group):
    """A run.h5 group's datasets by their columns' keys: a dataset's name writes a / in its key as %2F (a NUL as
    %00, a % as %25), and an older run.h5 kept such a key as groups inside groups (labharness.rundata.datasets)."""
    import re
    import h5py
    out = []
    if group is not None:
        group.visititems(lambda path, item: out.append((re.sub("%(25|2F|00)", lambda m: {
            "25": "%", "2F": "/", "00": "\x00"}[m.group(1)], path), item)) if isinstance(item, h5py.Dataset) else None)
    return out


class Run:
    """A run's data, read-only. data[key]: a column (1-D, one value per point) or a trace (2-D: points x samples,
    NaN-padded); x(key): a trace's x values (2-D); units[key]; meta: the run (plan, status, times...); fits: the fits
    kept with it; keys(): its columns. Read from run.h5 (h5py) or a snapshot (.npz) of a run still being measured."""

    def __init__(self, run_id, info):
        self.id, self.folder = run_id, info.get("folder")
        self.path = info.get("h5") or info.get("npz")
        self._data, self._units, self._meta, self._fits, self._x = {}, {}, {}, {}, {}
        self._info = info
        self._loaded = False

    # read on first use, whichever comes first: run.data[key] before anything else was {} (a KeyError)
    data = property(lambda self: self._loaded_part("_data"))
    units = property(lambda self: self._loaded_part("_units"))
    meta = property(lambda self: self._loaded_part("_meta"))
    fits = property(lambda self: self._loaded_part("_fits"))

    def _loaded_part(self, name):
        self._load()
        return getattr(self, name)

    def _load(self):
        if self._loaded:
            return
        self._loaded = True
        import numpy as np
        if self._info.get("h5"):
            import h5py
            with h5py.File(self.path, "r") as f:
                # as Kelvin reads it (given): with what derived.h5 corrected since, as a redate's measured_at
                given = self._info.get("meta")
                self._meta = given if isinstance(given, dict) else json.loads(f.attrs.get("meta_json", "{}"))
                for k, ds in _columns(f.get("points")):
                    v = ds[()]
                    self._data[k] = np.array([x.decode("utf-8") if isinstance(x, bytes) else str(x) for x in v]) \
                        if ds.dtype.kind in "OSU" else np.asarray(v, dtype=float)
                    self._units[k] = str(ds.attrs.get("unit", ""))
                traces = dict(_columns(f.get("traces")))
                for k, ds in traces.items():
                    base = k.rsplit(".", 1)[0]
                    if k.endswith((".x", ".axis")) and base in traces:
                        self._x[k] = ds[()]
                    elif not k.endswith(".length"):
                        self._data[k] = ds[()]
                        self._units[k] = str(ds.attrs.get("unit", ""))
                        self._units[k + " x"] = str(ds.attrs.get("x_unit", ""))
                for name, g in f.get("fits", {}).items():
                    item = {k: _value(v) for k, v in g.attrs.items()}
                    item.update({k: g[k][()] for k in g})
                    self._fits[name] = item
            if self._info.get("derived"):   # fits kept after the run (derived.h5): run.h5 never changes once kept
                with h5py.File(self._info["derived"], "r") as f:
                    for name, g in f.get("fits", {}).items():
                        item = {k: _value(v) for k, v in g.attrs.items()}
                        item.update({k: g[k][()] for k in g})
                        self._fits[name] = item
            # the readings its measurement chain names (R_xx), in ohms, as every other tool has them
            for name, c in (self._info.get("chain") or {}).items():
                raw = self._data.get(c.get("from"))
                if name in self._data or raw is None or getattr(raw, "ndim", 0) != 1:
                    continue
                v = np.asarray(raw, dtype=float) * c["factor"]
                own = self._data.get(c.get("source") or "")
                if own is not None and c.get("value") and np.unique(own[np.isfinite(own)]).size > 1:
                    with np.errstate(divide="ignore", invalid="ignore"):   # the excitation swept: its own current
                        v = np.where(own != 0, v * c["value"] / own, np.nan)
                self._data[name] = v
                self._units[name] = c.get("unit", "")
        else:
            with np.load(self.path, allow_pickle=False) as z:
                for k in z.files:
                    if k == "meta.json":
                        self._meta = json.loads(str(z[k]))
                    elif k == "columns.json":
                        cols = json.loads(str(z[k]))
                        self._units.update({c: (v or {}).get("unit", "") for c, v in cols.items()})
                    elif k.endswith((".x", ".axis")) and k.rsplit(".", 1)[0] in z.files:
                        self._x[k] = z[k]
                    else:
                        self._data[k] = z[k]

    def keys(self):
        self._load()
        return list(self.data)

    def __getitem__(self, key):
        self._load()
        if key not in self.data:
            raise KeyError("%s has no column %r (it has: %s)" % (self.id, key, ", ".join(self.data)))
        return self.data[key]

    def __contains__(self, key):
        self._load()
        return key in self.data

    def x(self, key):
        """A trace's x values, one row per point (from its recorded x values, or its start and stop)."""
        import numpy as np
        self._load()
        y = self[key]
        if key + ".x" in self._x:
            return np.asarray(self._x[key + ".x"], dtype=float)
        if key + ".axis" in self._x:
            ax = np.asarray(self._x[key + ".axis"], dtype=float)
            n = y.shape[1]
            return ax[:, :1] + (ax[:, 1:2] - ax[:, :1]) * np.arange(n)[None, :] / max(1, n - 1)
        return np.tile(np.arange(y.shape[1], dtype=float), (y.shape[0], 1))

    def __repr__(self):
        self._load()
        cols = ", ".join("%s%s" % (k, " (%s)" % self.units[k] if self.units.get(k) else "") for k in self.data)
        return "<run %s: %s>" % (self.id, cols)


class Runs(dict):
    def __missing__(self, key):
        raise KeyError("run_python was given no run %r (it has: %s); name it in runs" % (key, ", ".join(self)))


def _namespace(job, scratch, have):
    runs = Runs((rid, Run(rid, info)) for rid, info in job["runs"].items())
    counter = {"n": 0}

    def plot(*curves, title="", x_label="", y_label="", x_unit="", y_unit="", x_log=False, y_log=False, name=""):
        """A figure without Matplotlib, drawn by Kelvin: plot((x, y), (x2, y2, "label"), (x3, y3, "label", yerr),
        title=..., x_label=..., y_label=..., y_log=True); yerr: each point's error bar (Priya's Q against photon number
        had none, and a flat trend looked like a fall). An axis drawn from a run's own column (run['smu.V']) is named
        by it, in its unit, unless x_label or y_label says otherwise. Saved as a PNG in the scratch folder (and
        shown); returns its path."""
        from labharness import plotting
        drawn = []
        for c in curves:
            if len(c) not in (2, 3, 4):
                raise ValueError("each curve is (x, y), (x, y, label) or (x, y, label, yerr)")
            drawn.append(plotting.Curve(c[0], c[1], c[2] if len(c) > 2 else "", "", "line",
                                        c[3] if len(c) == 4 else None))
        for c, color in zip(drawn, plotting.colors_for(len(drawn))):
            c.color = color

        def column(values):   # a run's own column, as run[key] gave it: (its key, its unit); else none
            for r in runs.values():
                for k, v in r.data.items():
                    if v is values:
                        return k, r.units.get(k, "")
            return None
        named = {}
        for axis, i in (("x", 0), ("y", 1)):   # an axis is named by its column when every curve's is that one
            found = {column(c[i]) for c in curves}
            named[axis] = found.pop() if len(found) == 1 and None not in found else ("", "")
        counter["n"] += 1
        fig = plotting.Figure([plotting.Panel(drawn, x_label or named["x"][0], x_unit or named["x"][1],
                                              y_label or named["y"][0], y_unit or named["y"][1], bool(x_log),
                                              bool(y_log), x_given=bool(x_label), y_given=bool(y_label))], title)
        path = os.path.join(scratch, (name or "plot-%d" % counter["n"]) + ".png")
        with open(path, "wb") as f:
            f.write(plotting.to_png(fig))
        return path

    def save_figure(fig=None, name=""):
        """A Matplotlib figure (the current one by default) saved as a PNG in the scratch folder (and shown)."""
        import matplotlib.pyplot as plt
        fig = fig or plt.gcf()
        counter["n"] += 1
        path = os.path.join(scratch, (name or "figure-%d" % counter["n"]) + ".png")
        fig.savefig(path, dpi=110)
        return path
    ns = {"__name__": "__main__", "__builtins__": __builtins__, "runs": runs,
          "run": next(iter(runs.values()), None), "load_run": lambda run_id: runs[run_id], "plot": plot,
          "save_figure": save_figure, "scratch": scratch}
    if have.get("numpy"):
        import numpy
        ns["np"] = numpy
    return ns


def _save_open_figures(scratch):
    """Matplotlib figures the code left open, as PNGs (shown with the answer)."""
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return []
    out = []
    for num in plt.get_fignums():
        path = os.path.join(scratch, "figure-%s.png" % num)
        if not os.path.exists(path):
            try:
                plt.figure(num).savefig(path, dpi=110)
                out.append(path)
            except Exception as e:
                print("figure %s could not be saved: %s" % (num, e), file=sys.stderr)
    return out


def main():
    sys.dont_write_bytecode = True   # nothing written next to Python's own files
    for stream in (sys.stdout, sys.stderr):   # what it prints reaches Kelvin as UTF-8, whatever the console's
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    with open(sys.argv[1], encoding="utf-8") as f:
        job = json.load(f)
    sys.path[:] = list(dict.fromkeys([p for p in job.get("path") or [] if p] + sys.path))
    scratch = os.path.abspath(job["scratch"])
    os.chdir(scratch)
    have = _preload()
    with open(job["code"], encoding="utf-8") as f:
        code = f.read()
    ns = _namespace(job, scratch, have)
    _guard_h5py(scratch, job["runs"])
    reads = [r["folder"] for r in job["runs"].values() if r.get("folder")]
    for p in sys.path + [sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
                         os.path.dirname(sys.executable), getattr(sys, "_MEIPASS", "")]:
        if p and os.path.isdir(p):
            reads.append(p)
    sys.modules.pop("_overlapped", None)   # imported again only through the hook, which refuses it
    restricted = _low_integrity() if job.get("low_integrity") else "not asked"
    _install_hook(scratch, reads)
    if sys.stdin.readline().strip() != "go":   # Kelvin puts the process in its job object first
        os._exit(3)
    linecache.cache["<code>"] = (len(code), None, code.splitlines(True), "<code>")
    status = "ok"
    try:
        exec(compile(code, "<code>", "exec"), ns)
    except SystemExit as e:
        if e.code not in (None, 0):
            status = "error"
    except BaseException as e:   # the code's own frames, not this runner's
        traceback.print_exception(type(e), e, e.__traceback__.tb_next if e.__traceback__ else None)
        status = "error"
    _save_open_figures(scratch)
    sys.stdout.flush()
    sys.stderr.flush()
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump({"status": status, "available": have, "restricted": restricted}, f)


if __name__ == "__main__":
    main()
