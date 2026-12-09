"""Select working DNS servers and verify a disposable Android emulator's network."""
import argparse
import ipaddress
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess
import sys
import time

NAMES = ("connectivitycheck.gstatic.com", "www.google.com")
RESOLVER_FILES = (Path("/run/systemd/resolve/resolv.conf"), Path("/etc/resolv.conf"))


def candidates(texts):
    found = []
    for text in texts:
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 2 or parts[0] != "nameserver":
                continue
            try:
                ip = ipaddress.IPv4Address(parts[1])
            except ValueError:
                continue
            if not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local) and str(ip) not in found:
                found.append(str(ip))
    return found


def query_packet(name, ident):
    labels = b"".join(bytes([len(label)]) + label.encode("ascii") for label in name.split("."))
    return struct.pack("!HHHHHH", ident, 0x0100, 1, 0, 0, 0) + labels + b"\x00\x00\x01\x00\x01"


def valid_dns_response(response, ident):
    if len(response) < 12:
        return False
    ident2, flags, questions, answers, _, _ = struct.unpack("!HHHHHH", response[:12])
    return ident2 == ident and bool(flags & 0x8000) and not (flags & 0x020f) and questions == 1 and answers > 0


def resolves(server, name):
    ident = secrets.randbelow(65536)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.connect((server, 53))
            sock.send(query_packet(name, ident))
            return valid_dns_response(sock.recv(4096), ident)
    except OSError:
        return False


def select_dns(servers, probe=resolves):
    # Prefer the runner's actual upstream resolver over a loopback stub.
    # Public Google DNS is the documented emulator fallback; use it only if
    # both real connectivity-check domains resolve from this runner.
    choices = list(dict.fromkeys([*servers, "8.8.8.8", "8.8.4.4"]))
    return [server for server in choices[:8] if all(probe(server, name) for name in NAMES)][:2]


def active_validated(dump):
    match = re.search(r"^\s*Active default network:\s*(\d+)\s*$", dump, re.M)
    if not match:
        return False
    for line in dump.splitlines():
        if "NetworkAgentInfo{" not in line:
            continue
        network = re.search(r"\bnetwork[({](\d+)[)}]", line)
        caps = re.search(r"\bCapabilities:\s*([A-Z0-9_&]+)", line)
        if network and network.group(1) == match.group(1) and caps:
            return {"INTERNET", "VALIDATED"} <= set(caps.group(1).split("&"))
    return False


def adb(*args):
    result = subprocess.run(["adb", "shell", *args], check=True, text=True, capture_output=True, timeout=15)
    return result.stdout.strip()


def ready(output, shell=adb, sleep=time.sleep):
    if shell("getprop", "ro.kernel.qemu") != "1":
        raise RuntimeError("Network recovery is restricted to disposable Android emulators")
    output.mkdir(parents=True, exist_ok=True)
    for phase in range(2):
        stable = 0
        for _ in range(12):
            dump = shell("dumpsys", "connectivity")
            (output / "connectivity-preflight.txt").write_text(dump + "\n", encoding="utf-8")
            stable = stable + 1 if active_validated(dump) else 0
            if stable >= 2:
                print("Emulator default network is validated.")
                return
            sleep(2)
        if phase == 0:
            print("Emulator network is not validated; reconnect Wi-Fi once.")
            shell("svc", "wifi", "disable")
            try:
                sleep(2)
            finally:
                shell("svc", "wifi", "enable")
    raise RuntimeError("CI environment: emulator default network not validated; see connectivity-preflight.txt")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("dns", "ready"))
    parser.add_argument("--diagnostics", type=Path, default=Path("interface-diagnostics"))
    args = parser.parse_args()
    if args.mode == "dns":
        texts = [path.read_text() for path in RESOLVER_FILES if path.is_file()]
        servers = select_dns(candidates(texts))
        if not servers:
            print("No directly verified DNS resolver; keep emulator defaults and enforce network preflight.", file=sys.stderr)
        print("servers=" + ",".join(servers))
    else:
        ready(args.diagnostics)


if __name__ == "__main__":
    main()
