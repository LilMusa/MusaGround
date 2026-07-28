# MusaGround

Mods for **Brave Fencer Musashi** (SLUS-00726) running natively under
[PSXRecomp](https://github.com/saironbusatto/MusashiRecomp).

Long-term goal: an arena where several players absorb Musashi's powers with
Lumina and fight each other. That is a total conversion and it is not close —
see [Status](#status) for what is actually proven today.

Nothing here contains game code or assets. You supply your own disc and BIOS.

## How mods work here (and why not the obvious way)

The natural way to mod a statically recompiled game is `ld --wrap` on the
generated C. **That does not work for this game.** BFM streams its gameplay
logic from disc as *overlays*, loaded above the static text end at
`0x80074800`. The damage routine lives at `0x8014BC80` and appears in neither
the recompiler's 4386 statically recompiled functions nor a Ghidra decompilation
of the static EXE. At link time there is nothing to wrap.

What works — verified on a live session — is writing MIPS instructions directly
into RAM. NOPing the store at `0x8014BCB4` stopped damage outright: HP froze and
stopped responding to hits. PSXRecomp's dirty-RAM interpreter executes patched
code (its `CLAUDE.md` rule 18), so a RAM patch is honoured for static and
overlay code alike.

So a mod is a list of `(address, expected bytes, replacement bytes)`, applied
over the runtime's TCP debug server once the target overlay is resident.

### Two rules the loader enforces

1. **Verify before writing.** An overlay address only means something while that
   overlay is loaded. After an eviction, an unrelated overlay can occupy the
   same address — patching blind would corrupt it. Every patch declares the
   bytes it expects; a mismatch is skipped, never forced.
2. **Re-apply after reload.** Overlays come and go. The loader watches and
   re-applies when a target reappears.

## Usage

The game must be running with a debug-tools build
(`-DPSX_DEBUG_TOOLS=ON -DPSX_LAUNCHER=OFF`), which listens on port 4370.

```sh
# apply and keep watching for overlay reloads
tools/musaground.py patches/invulnerable.json

# apply once and exit
tools/musaground.py patches/invulnerable.json --once

# put the original instructions back
tools/musaground.py patches/invulnerable.json --revert
```

### Writing a patch

```json
{
  "name": "Invulnerability",
  "patches": [
    {
      "name": "no_damage_store",
      "addr": "0x8014BCB4",
      "expect": "A4228EB4",
      "replace": "00000000",
      "note": "NOP the sh $v0,0x8EB4($at) inside FUN_8014BC80"
    }
  ]
}
```

`expect` and `replace` are the 32-bit instruction as a disassembler prints it;
the loader handles the little-endian byte order.

## What is known about the game

Confirmed by differential RAM scanning against a live playthrough, then
cross-checked against decompiled overlay code:

| Address | Meaning |
|---|---|
| `0x80078EB4` | HP current |
| `0x80078EB6` | HP maximum (growable, clamped to 1634) |
| `0x80078EB8` | BP current |

| Function | Behaviour |
|---|---|
| `0x8014BC80` | `HP -= dmg`; if `dmg > HP`, `HP = 0` and the death flag clears |
| `0x8014BCC0` | `HP -= dmg` floored at 1 — damage that cannot kill |
| `0x8014BCEC` | adds to HP maximum, clamped to 1634 |
| `0x8014BD24` | adds to BP |

Two separate damage routines is a useful distinction for PvP: an arena that
should never hard-kill can route through the non-killing one.

Full notes, including method, live in `games/musashi/RAM_MAP.md` in the
MusashiRecomp repo.

## Status

Proven:

- the game boots and plays natively
- the player stat block is located and confirmed
- overlay code can be patched at runtime, and the patch takes effect
- this loader applies, verifies, reverts, and refuses a patch whose target does
  not match

Not proven, and the honest blocker for everything above the toy level:

- **a second controllable character has never been put on screen.** That is the
  project's go/no-go. Until it is answered, the arena is an idea, not a plan.
- the actor/entity system is not understood
- the Lumina power system is not located
- there is no networking of any kind, and the engine never had any

The closest comparable project, `sm64ex-coop`, rested on years of community work
producing a *named* decompilation. Here the corpus is machine-generated and
unnamed. This may not work out.
