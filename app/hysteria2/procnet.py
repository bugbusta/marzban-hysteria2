"""Linux /proc helpers: who owns which UDP/TCP socket, is a PID really our hysteria process."""
import os
from typing import Dict, List, Optional, Tuple


def _hex_addr(h: str, v6: bool) -> str:
    import socket
    import struct
    raw = bytes.fromhex(h)
    if v6:
        # /proc prints four host-order 32-bit words
        words = struct.unpack("<4I", raw)
        return socket.inet_ntop(socket.AF_INET6, struct.pack(">4I", *words))
    return socket.inet_ntop(socket.AF_INET, raw[::-1])


def listeners(proto: str) -> List[Tuple[str, int, int]]:
    """Return [(address, port, inode)] of bound sockets. proto: 'udp' or 'tcp'."""
    out = []
    for fname, v6 in ((proto, False), (proto + "6", True)):
        try:
            with open(f"/proc/net/{fname}") as f:
                next(f)
                for line in f:
                    parts = line.split()
                    local, state, inode = parts[1], parts[3], int(parts[9])
                    if proto == "tcp" and state != "0A":  # LISTEN only
                        continue
                    if inode == 0:
                        continue
                    addr_hex, port_hex = local.split(":")
                    out.append((_hex_addr(addr_hex, v6), int(port_hex, 16), inode))
        except (FileNotFoundError, PermissionError, StopIteration):
            continue
    return out


def socket_inodes_of(pid: int) -> set:
    inodes = set()
    try:
        for fd in os.listdir(f"/proc/{pid}/fd"):
            try:
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                continue
            if link.startswith("socket:["):
                inodes.add(int(link[8:-1]))
    except (FileNotFoundError, PermissionError):
        pass
    return inodes


def process_owning(inode: int) -> Optional[Dict]:
    """Best-effort: find the process holding a socket inode (needs same-PID-namespace access)."""
    needle = f"socket:[{inode}]"
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                try:
                    if os.readlink(f"/proc/{pid}/fd/{fd}") == needle:
                        with open(f"/proc/{pid}/comm") as f:
                            return {"pid": int(pid), "name": f.read().strip()}
                except OSError:
                    continue
        except OSError:
            continue
    return None


def start_ticks(pid: int) -> Optional[int]:
    """Process start time (clock ticks since boot); identifies a PID across recycling."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            data = f.read()
        # field 22; the comm field may contain spaces/parens, so split after the last ')'
        return int(data.rsplit(")", 1)[1].split()[19])
    except (FileNotFoundError, ProcessLookupError, IndexError, ValueError):
        return None


def cmdline(pid: int) -> List[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
    except (FileNotFoundError, ProcessLookupError):
        return []
