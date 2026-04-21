"""
Minimal zero-dependency runner for tests/test_pipeline.py.

Useful in environments where pytest is unavailable. Implements just enough of
the monkeypatch surface the tests use.

Run with:
    python tests/run_tests.py
"""
from __future__ import annotations

import importlib
import sys
import traceback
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


def _run(name, fn):
    mp = _MiniMonkeyPatch()
    try:
        fn(mp)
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

    tests = [
        ("test_long_fvg_orb_end_to_end", mod.test_long_fvg_orb_end_to_end),
        ("test_no_breakout_no_signal", mod.test_no_breakout_no_signal),
    ]

    all_ok = all(_run(n, f) for n, f in tests)
    print()
    print("ALL PASSED" if all_ok else "SOME FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
