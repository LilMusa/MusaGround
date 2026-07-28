#!/usr/bin/env python3
"""musaground — apply MIPS patches to a running Brave Fencer Musashi.

WHY THIS EXISTS, AND WHY IT IS NOT A LINKER TRICK
-------------------------------------------------
The obvious way to mod a statically recompiled game is `ld --wrap` on the
generated C functions. That does not work here: BFM keeps its gameplay logic in
OVERLAYS streamed off the disc, above the static text end at 0x80074800. The
damage routine sits at 0x8014BC80 and exists in neither the recompiler's 4386
statically recompiled functions nor the Ghidra corpus of the static EXE. There
is nothing at link time to wrap.

What does work — verified on a live session — is writing MIPS instructions
straight into RAM: NOPing the store at 0x8014BCB4 stopped damage outright. The
runtime's dirty-RAM interpreter executes patched code (PSXRecomp CLAUDE.md rule
18), so a RAM patch is honoured uniformly for static and overlay code.

So a mod here is a set of (address, expected bytes, replacement bytes) applied
over the debug server once the target code is resident.

THE TWO RULES THIS TOOL ENFORCES
--------------------------------
1. VERIFY BEFORE WRITING. An overlay address is only meaningful while that
   overlay is loaded. After an eviction some unrelated overlay can occupy the
   same address, and patching it blind would corrupt whatever is now there.
   Every patch declares the bytes it expects to find; a mismatch is skipped, not
   forced.
2. RE-APPLY AFTER RELOAD. Overlays come and go. The tool watches and re-applies
   a patch when its target reappears, and notices when it disappears.

Usage:
    musaground.py <patchfile.json> [--port 4370] [--once] [--revert]

Patch file format:
    {
      "name": "...",
      "patches": [
        {"name": "...", "addr": "0x8014BCB4",
         "expect": "A4228EB4", "replace": "00000000",
         "note": "why"}
      ]
    }
`expect`/`replace` are big-endian-written hex of the 32-bit instruction as it
reads in a disassembler; the tool converts to the little-endian byte order the
console actually stores.
"""
import argparse
import json
import socket
import sys
import time


class DebugClient:
    """One-shot-per-command client. The server closes between commands, so
    reconnecting per call is the protocol, not an inefficiency."""

    def __init__(self, port=4370, host="127.0.0.1", timeout=8.0):
        self.addr = (host, port)
        self.timeout = timeout

    def cmd(self, obj):
        s = socket.create_connection(self.addr, timeout=self.timeout)
        try:
            s.sendall((json.dumps(obj) + "\n").encode())
            buf = b""
            s.settimeout(self.timeout)
            while not buf.endswith(b"\n"):
                chunk = s.recv(1 << 20)
                if not chunk:
                    break
                buf += chunk
            return json.loads(buf)
        finally:
            s.close()

    def read(self, addr, length):
        r = self.cmd({"cmd": "read_ram", "addr": hex(addr), "len": length})
        if not r.get("ok"):
            return None
        raw = r.get("hex") or r.get("data")
        return bytes.fromhex(raw) if raw else None

    def write_bytes(self, addr, data):
        for i, b in enumerate(data):
            r = self.cmd({"cmd": "write_ram", "addr": hex(addr + i), "val": hex(b)})
            if not r.get("ok"):
                return False
        return True


def insn_to_le_bytes(hex_word):
    """'A4228EB4' -> the four bytes as stored little-endian."""
    word = int(hex_word, 16)
    return bytes([word & 0xFF, (word >> 8) & 0xFF,
                  (word >> 16) & 0xFF, (word >> 24) & 0xFF])


def phys(addr):
    """KSEG0/KSEG1 -> physical. read_ram/write_ram address RAM directly."""
    return addr & 0x1FFFFFFF


class Patch:
    def __init__(self, d):
        self.name = d.get("name", "?")
        self.addr = int(d["addr"], 16)
        self.expect = insn_to_le_bytes(d["expect"])
        self.replace = insn_to_le_bytes(d["replace"])
        self.note = d.get("note", "")
        self.applied = False

    def state(self, cli):
        """'applied' | 'ready' | 'absent' — absent means the overlay holding
        this address is not resident (or something else is)."""
        cur = cli.read(phys(self.addr), len(self.expect))
        if cur is None:
            return "absent"
        if cur == self.replace:
            return "applied"
        if cur == self.expect:
            return "ready"
        return "absent"


def run(path, port, once, revert):
    doc = json.load(open(path))
    patches = [Patch(p) for p in doc["patches"]]
    cli = DebugClient(port=port)

    print("musaground: %s — %d patch(es)" % (doc.get("name", path), len(patches)))
    for p in patches:
        print("  %-28s %08X  %s" % (p.name, p.addr, p.note))
    print()

    try:
        cli.cmd({"cmd": "ping"})
    except Exception as e:
        print("nao consegui falar com o jogo na porta %d: %s" % (port, e))
        print("o jogo esta rodando? o build precisa de PSX_DEBUG_TOOLS=ON.")
        return 1

    if revert:
        for p in patches:
            if p.state(cli) == "applied":
                cli.write_bytes(phys(p.addr), p.expect)
                print("revertido: %s" % p.name)
            else:
                print("nada a reverter: %s" % p.name)
        return 0

    seen_absent = set()
    while True:
        for p in patches:
            st = p.state(cli)
            if st == "ready":
                if cli.write_bytes(phys(p.addr), p.replace):
                    p.applied = True
                    seen_absent.discard(p.name)
                    print("aplicado: %s @ %08X" % (p.name, p.addr))
            elif st == "applied":
                if not p.applied:
                    p.applied = True
                    print("ja estava aplicado: %s" % p.name)
            else:
                # Only announce the transition, not every poll.
                if p.applied or p.name not in seen_absent:
                    print("alvo ausente (overlay nao residente?): %s" % p.name)
                    seen_absent.add(p.name)
                p.applied = False
        if once:
            return 0
        time.sleep(2.0)


def main():
    ap = argparse.ArgumentParser(description="Apply MIPS patches to a running BFM.")
    ap.add_argument("patchfile")
    ap.add_argument("--port", type=int, default=4370)
    ap.add_argument("--once", action="store_true",
                    help="apply once and exit instead of watching for reloads")
    ap.add_argument("--revert", action="store_true",
                    help="restore the original bytes")
    a = ap.parse_args()
    try:
        return run(a.patchfile, a.port, a.once, a.revert)
    except KeyboardInterrupt:
        print("\ninterrompido")
        return 0


if __name__ == "__main__":
    sys.exit(main())
