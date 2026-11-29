"""Find an Android device exposing adb-over-TCP on the local network.

Why this exists: on Android 9 there is no mDNS service advertising for adb
(that is Android 11+), and ``adb tcpip`` drops the USB link. So the device can
become unreachable with no way to ask it for its own IP. Scanning the local
/24 for open port 5555 is the reliable way back - and doubles as a "find
device" button for old Android versions.

Usage::

    python scripts\\find_adb_wifi.py
    python scripts\\find_adb_wifi.py --connect
    python scripts\\find_adb_wifi.py --subnet 192.168.1 --port 5555
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ipaddress
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import adb  # noqa: E402


def local_ipv4() -> str | None:
    """The IPv4 address Windows would use to reach the internet (no packets sent)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()


def port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        try:
            return probe.connect_ex((host, port)) == 0
        except OSError:
            return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Cari adb-over-TCP di jaringan lokal")
    parser.add_argument("--port", type=int, default=5555)
    parser.add_argument("--subnet", default="", help="mis. 192.168.1 (default: subnet PC)")
    parser.add_argument(
        "--connect", action="store_true", help="adb connect ke setiap hasil temuan"
    )
    args = parser.parse_args()

    own = local_ipv4()
    if not own:
        print("tidak bisa menentukan IP lokal")
        return 1
    base = (
        ipaddress.ip_network(args.subnet + ".0/24", strict=False)
        if args.subnet
        else ipaddress.ip_network(own + "/24", strict=False)
    )
    print(f"IP PC  : {own}")
    print(f"scan   : {base} port {args.port}")

    found: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        futures = {pool.submit(port_open, str(h), args.port): str(h) for h in base.hosts()}
        for future in concurrent.futures.as_completed(futures):
            host = futures[future]
            try:
                if future.result():
                    found.append(host)
                    print(f"  port {args.port} TERBUKA: {host}")
            except Exception:  # noqa: BLE001
                pass

    if not found:
        print("tidak ada host dengan port itu terbuka.")
        print("  cek: HP tersambung Wi-Fi yang sama? AP isolation / guest network mati?")
        print("  cek: 'adb tcpip 5555' sudah dijalankan (butuh USB sekali)?")
        return 1

    for host in found:
        if args.connect:
            print(f"  connect {host}:{args.port} -> {adb.connect(host, args.port).strip()}")
    print(adb.run(["devices", "-l"], timeout=25))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
