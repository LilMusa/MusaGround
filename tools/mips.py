#!/usr/bin/env python3
"""Minimal MIPS R3000A assembler — just enough to inject a hook into BFM.

WHY A HOOK NEEDS MORE THAN THE BYTE PATCHER
-------------------------------------------
musaground.py replaces an instruction in place: same address, same length. That
covers "stop this store from happening" (NOP the damage write) but not "run my
code here", which is what everything past the toy level needs — a second player
means calling the update pipeline twice per frame with different state, and
there is no way to express that as an in-place substitution.

So: reserve scratch RAM, assemble a trampoline into it, and redirect the first
instruction of the target function at it. The runtime's dirty-RAM interpreter
(PSXRecomp CLAUDE.md rule 18) executes both the patched site and the scratch
code, because both are RAM the guest never contained at recompile time.

THE DELAY SLOT IS THE WHOLE PROBLEM
-----------------------------------
MIPS executes the instruction after a jump before the jump lands. Overwriting
one instruction with `j scratch` therefore destroys that instruction AND leaks
the next one, which runs as the delay slot before control leaves. Reordering a
function prologue that way corrupts the stack frame:

    +0: addiu $sp,$sp,-0x18     <- overwritten by `j`
    +4: sw    $ra,0x14($sp)     <- runs as delay slot, with $sp NOT yet adjusted

The fix used here is to claim BOTH instructions — `j scratch` plus a `nop`
delay slot — and re-execute the two displaced instructions inside the
trampoline, in their original order, before jumping back to site+8.

A displaced instruction that is itself a branch or jump cannot be relocated
this way (its target is PC-relative, or it owns its own delay slot), so
build_counter_hook rejects those rather than emit something subtly wrong.

REGISTER SAFETY
---------------
The trampoline clobbers $at and $v0. At a function entry the live registers are
$a0-$a3, $sp, $gp, $ra and the callee-saved $s0-$s7/$fp; $at, $v0-$v1 and
$t0-$t9 are caller-saved and dead by the O32 ABI. So a hook at a function's
first instruction may use them freely. A hook anywhere else may NOT — this
module is deliberately only safe at function entry.
"""

AT, V0 = 1, 2

_BRANCH_OPCODES = {0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x01}
_JR_JALR_FUNCTS = {0x08, 0x09}


def lui(rt: int, imm16: int) -> int:
    return 0x3C000000 | (rt << 16) | (imm16 & 0xFFFF)


def addiu(rt: int, rs: int, imm16: int) -> int:
    return 0x24000000 | (rs << 21) | (rt << 16) | (imm16 & 0xFFFF)


def lw(rt: int, off16: int, rs: int) -> int:
    return 0x8C000000 | (rs << 21) | (rt << 16) | (off16 & 0xFFFF)


def sw(rt: int, off16: int, rs: int) -> int:
    return 0xAC000000 | (rs << 21) | (rt << 16) | (off16 & 0xFFFF)


def j(target: int) -> int:
    return 0x08000000 | ((target >> 2) & 0x03FFFFFF)


def nop() -> int:
    return 0x00000000


def hi_lo(addr: int) -> tuple[int, int]:
    """Split a 32-bit address for the lui/offset pair.

    The memory-op offset is SIGN-extended, so a low half >= 0x8000 subtracts
    0x10000 from the effective address; the high half is pre-incremented to
    cancel that. Getting this wrong puts the access 64 KB away.
    """
    lo = addr & 0xFFFF
    hi = (addr >> 16) & 0xFFFF
    if lo & 0x8000:
        hi = (hi + 1) & 0xFFFF
        lo -= 0x10000
    return hi, lo


def is_relocatable(word: int) -> bool:
    """False for anything whose meaning depends on where it sits."""
    op = (word >> 26) & 0x3F
    if op in _BRANCH_OPCODES:
        return False
    if op == 0x00 and (word & 0x3F) in _JR_JALR_FUNCTS:
        return False
    if op in (0x10, 0x11, 0x12, 0x13) and ((word >> 21) & 0x1F) == 0x08:
        return False  # coprocessor branch (bc1t/bc0f/...)
    return True


def words_to_bytes(words) -> bytes:
    out = bytearray()
    for w in words:
        out += bytes([w & 0xFF, (w >> 8) & 0xFF, (w >> 16) & 0xFF, (w >> 24) & 0xFF])
    return bytes(out)


def bytes_to_words(data: bytes) -> list[int]:
    return [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]


def build_counter_hook(site: int, counter: int, code: int, displaced: list[int]):
    """A hook that increments a u32 at `counter` every time `site` is entered.

    site      first instruction of the hooked function
    counter   scratch word to increment
    code      where the trampoline is assembled (4-byte aligned)
    displaced the two original words at site and site+4

    Returns (code_words, patch_words) — write code_words at `code`, then
    patch_words at `site`. Patch the site LAST: until it lands the trampoline
    is unreachable, so a half-written trampoline is never entered.
    """
    if len(displaced) != 2:
        raise ValueError("need exactly the two words at site and site+4")
    for i, w in enumerate(displaced):
        if not is_relocatable(w):
            raise ValueError(
                "instruction at site+%d (0x%08X) is a branch/jump and cannot be "
                "relocated into a trampoline; hook a different site" % (i * 4, w))
    hi, lo = hi_lo(counter)
    code_words = [
        lui(AT, hi),
        lw(V0, lo, AT),
        addiu(V0, V0, 1),
        sw(V0, lo, AT),
        displaced[0],
        displaced[1],
        j(site + 8),
        nop(),
    ]
    return code_words, [j(code), nop()]


def _self_check():
    # Encodings cross-checked against the MIPS R3000A opcode map.
    assert lui(AT, 0x801F) == 0x3C01801F, hex(lui(AT, 0x801F))
    assert addiu(V0, V0, 1) == 0x24420001, hex(addiu(V0, V0, 1))
    assert lw(V0, 0x7000, AT) == 0x8C227000, hex(lw(V0, 0x7000, AT))
    assert sw(V0, 0x7000, AT) == 0xAC227000, hex(sw(V0, 0x7000, AT))
    assert j(0x80146084) == 0x08051821, hex(j(0x80146084))
    assert nop() == 0

    # Sign-extension compensation: 0x8000 low half must bump the high half.
    assert hi_lo(0x801F7000) == (0x801F, 0x7000)
    assert hi_lo(0x8007FFF0) == (0x8008, -16)
    hi, lo = hi_lo(0x8007FFF0)
    assert ((hi << 16) + lo) & 0xFFFFFFFF == 0x8007FFF0

    # Branches must be refused, ordinary instructions accepted.
    assert not is_relocatable(0x08051821)          # j
    assert not is_relocatable(0x03E00008)          # jr $ra
    assert not is_relocatable(0x1440FFFE)          # bne
    assert is_relocatable(0x27BDFFE8)              # addiu $sp,$sp,-24
    assert is_relocatable(0xAFBF0014)              # sw $ra,0x14($sp)

    # A full hook round-trips: the trampoline re-runs both displaced words in
    # order and returns to site+8.
    site, counter, code = 0x8014607C, 0x801F7000, 0x801F7010
    displaced = [0x27BDFFE8, 0xAFBF0014]
    cw, pw = build_counter_hook(site, counter, code, displaced)
    assert len(cw) == 8 and cw[4:6] == displaced
    assert cw[6] == j(site + 8) and cw[7] == nop()
    assert pw == [j(code), nop()]
    assert bytes_to_words(words_to_bytes(cw)) == cw

    try:
        build_counter_hook(site, counter, code, [0x03E00008, 0x00000000])
    except ValueError:
        pass
    else:
        raise AssertionError("a jr in the displaced pair must be refused")

    print("mips.py: self-check ok")


if __name__ == "__main__":
    _self_check()
