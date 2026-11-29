"""Print the signatures of the pymobiledevice3 APIs SolDev Mirror needs.

Usage: python scripts\\introspect_screen_stream.py
"""

from __future__ import annotations

import inspect

TARGETS = [
    "pymobiledevice3.remote.core_device.screen_stream",
    "pymobiledevice3.remote.core_device.hid_service",
]


def describe(module_name: str) -> None:
    print(f"\n{'=' * 70}\n{module_name}\n{'=' * 70}")
    try:
        module = __import__(module_name, fromlist=["*"])
    except Exception as exc:  # noqa: BLE001
        print("  gagal import:", exc)
        return
    for name, obj in vars(module).items():
        if name.startswith("_"):
            continue
        if inspect.isclass(obj) and obj.__module__ == module.__name__:
            print(f"\nclass {name}")
            for member_name, member in vars(obj).items():
                if member_name.startswith("_") and member_name != "__init__":
                    continue
                if inspect.isfunction(member) or isinstance(member, (staticmethod, classmethod)):
                    try:
                        print(f"    def {member_name}{inspect.signature(member)}")
                    except (TypeError, ValueError):
                        print(f"    def {member_name}(...)")
            for base in obj.__mro__[1:3]:
                if base is not object and base.__module__.startswith("pymobiledevice3"):
                    print(f"    (bases: {base.__module__}.{base.__name__})")
        elif inspect.isfunction(obj) and obj.__module__ == module.__name__:
            try:
                print(f"  def {name}{inspect.signature(obj)}")
            except (TypeError, ValueError):
                print(f"  def {name}(...)")
        elif isinstance(obj, (int, str, bytes)) and name.isupper():
            value = repr(obj)
            print(f"  {name} = {value[:80]}")


for target in TARGETS:
    describe(target)
