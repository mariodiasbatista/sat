"""
Minimal zero-dependency runner for tests/test_pipeline.py.

Implements just enough of pytest's fixture surface that the tests use:
  - monkeypatch (setattr with automatic undo)
  - capsys (capture stdout/stderr and expose readouterr())

Run with:
    python tests/run_tests.py
"""
from __future__ import annotations

import importlib
import inspect
import io
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


class _MiniMonkeyPatch:
    def __init__(self):
        self._undo = []

    def setattr(self, target, name, value):
        self._undo.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    def unwind(self):
        for target, name, original in reversed(self._undo):
            setattr(target, name, original)
        self._undo.clear()


class _Captured:
    def __init__(self, out: str, err: str):
        self.out = out
        self.err = err


class _MiniCapSys:
    """Captures stdout/stderr. readouterr() returns everything captured so far
    and resets the buffers, matching pytest's behavior."""
    def __init__(self, out_buf: io.StringIO, err_buf: io.StringIO):
        self._out = out_buf
        self._err = err_buf

    def readouterr(self) -> _Captured:
        out = self._out.getvalue()
        err = self._err.getvalue()
        self._out.seek(0); self._out.truncate()
        self._err.seek(0); self._err.truncate()
        return _Captured(out, err)


def _run(name, fn) -> bool:
    mp = _MiniMonkeyPatch()
    out_buf, err_buf = io.StringIO(), io.StringIO()
    cs = _MiniCapSys(out_buf, err_buf)

    # Inject only the fixtures the test actually asks for
    sig = inspect.signature(fn)
    kwargs = {}
    if "monkeypatch" in sig.parameters:
        kwargs["monkeypatch"] = mp
    if "capsys" in sig.parameters:
        kwargs["capsys"] = cs

    try:
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            fn(**kwargs)
    except AssertionError as e:
        mp.unwind()
        print(f"FAIL  {name}: {e}")
        return False
    except Exception:
        mp.unwind()
        print(f"ERROR {name}:")
        traceback.print_exc()
        return False
    mp.unwind()
    print(f"PASS  {name}")
    return True


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    mod = importlib.import_module("test_pipeline")

    # Discover test_* functions in declaration order
    tests = [
        (name, obj) for name, obj in inspect.getmembers(mod, inspect.isfunction)
        if name.startswith("test_") and inspect.getmodule(obj) is mod
    ]
    # Sort by source line to preserve file order
    tests.sort(key=lambda t: inspect.getsourcelines(t[1])[1])

    all_ok = True
    for name, fn in tests:
        if not _run(name, fn):
            all_ok = False

    print()
    print("ALL PASSED" if all_ok else "SOME FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
