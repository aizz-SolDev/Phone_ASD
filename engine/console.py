"""Make console output unable to crash the app.

Two Windows traps are handled here, once:

* a ``--windowed`` frozen build has ``sys.stdout is None``, so ``print()`` raises;
* the console code page (cp1252/cp437) cannot encode every character, and a
  device name really does contain them - an iPhone called "Dio's." carries a
  typographic apostrophe (U+2019) that crashed the session logger with
  ``UnicodeEncodeError`` until this existed.
"""

from __future__ import annotations

import os
import sys


def harden_streams() -> None:
    """Give ``print()`` a working sink that never raises on odd characters."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass
            continue

        # A console stream writes through the Win32 API, so only the error
        # handler needs relaxing; a redirected stream can be UTF-8 outright.
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            try:
                stream.reconfigure(errors="replace")
            except Exception:  # noqa: BLE001 - cosmetic only
                pass


def child_env() -> dict:
    """Environment for child processes so their output is UTF-8, not cp1252.

    Without this a JSON payload read back from a child arrives with U+FFFD in
    place of non-ASCII characters.
    """
    environment = dict(os.environ)
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    return environment
