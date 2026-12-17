"""Compare three complete block effect chain handlers."""

import argparse, ctypes as c, json, random, struct, subprocess
from pathlib import Path
from original import Original, BOARD, MASK
from verify_animation import Animation
from verify_timer import Timer


class Combined(c.Structure):
    _fields_ = [
        ("timer", Timer),
        ("effect", c.c_int16),
        ("effect_target", c.c_int16),
        ("effect_step", c.c_int16),
        ("amount", c.c_uint8),
        ("amount_target", c.c_uint8),
        ("amount_step", c.c_int16),
        ("field_93", c.c_uint8),
        ("field_95", c.c_uint8),
        ("handler", c.c_uint32),
    ]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("executable", type=Path)
    p.add_argument("--build-dir", type=Path, required=True)
    a = p.parse_args()
    a.build_dir.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "source"
    lib = a.build_dir.resolve() / "block.dylib"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            *[
                str(source / name)
                for name in (
                    "block_chain.c",
                    "block_fade.c",
                    "byte_transition.c",
                    "block_motion.c",
                    "word_transition.c",
                    "block_update.c",
                    "animation.c",
                    "timer.c",
                )
            ],
            "-o",
            str(lib),
        ],
        check=True,
    )
    n = c.CDLL(str(lib))
    n.vertrix_block_chain_update.argtypes = [
        c.POINTER(Animation),
        c.POINTER(c.c_uint32),
        c.c_size_t,
        c.c_uint32,
        c.POINTER(c.c_uint32),
        c.POINTER(Combined),
    ]
    o = Original(a.executable)
    rng = random.Random(0x44C860)
    linked = 0

    def node(address, count, kind, frames=0, children=0, indices=0):
        o.cpu.mem_write(address, struct.pack("<6I", frames, count, 0, children, indices, kind))

    for case in range(3072):
        count = rng.randrange(1, 65)
        ids = [rng.getrandbits(32) for _ in range(64)]
        mapping = [rng.randrange(64) for _ in range(count)]
        second = [rng.randrange(64) for _ in range(64)]
        depth = case % 3
        o.cpu.mem_write(0x803000, struct.pack("<64I", *ids))
        node(0x802000, 64, 0, frames=0x803000)
        if depth:
            o.cpu.mem_write(0x803400, struct.pack("<" + "I" * count, *([0x802100 if depth == 2 else 0x802000] * count)))
            o.cpu.mem_write(0x803800, struct.pack("<" + "I" * count, *mapping))
            node(MASK, count, 1, children=0x803400, indices=0x803800)
            if depth == 2:
                o.cpu.mem_write(0x803A00, struct.pack("<64I", *([0x802000] * 64)))
                o.cpu.mem_write(0x803C00, struct.pack("<64I", *second))
                node(0x802100, 64, 1, children=0x803A00, indices=0x803C00)
            resolved = [ids[second[index] if depth == 2 else index] for index in mapping]
            linked += 1
        else:
            node(MASK, count, rng.choice([0, 2, 16, 0xFFFFFFFF]), frames=0x803000)
            resolved = ids[:count]
            period = rng.randrange(65)
            counter = rng.randrange(129) * (period or 1)
            elapsed = rng.randrange(129) * (period or 1)
            frame = rng.randrange(count)
            animation = Animation(Timer(counter, period), frame, count)
            frames = (c.c_uint32 * count)(*resolved)
            descriptor = c.c_uint32(rng.getrandbits(32))
            raw = bytearray(rng.randbytes(0x160))
            combined = Combined(
                Timer(rng.getrandbits(32), rng.choice([0, 1, 100, 0xFFFFFFFF])),
                rng.randrange(-32768, 32768),
                rng.randrange(-32768, 32768),
                rng.randrange(-32768, 32768),
                rng.randrange(256),
                rng.randrange(256),
                rng.randrange(-32768, 32768),
                rng.randrange(256),
                rng.randrange(256),
                rng.choice([0x44D1E0, 0x44D250, 0x44D2C0, 0x44D480, 0x44D4F0, 0x44D7D0, 0x44D840, 0x44DC80]),
            )
            if case % 8 == 0:
                combined.effect = 100 if combined.handler == 0x44D1E0 else (-100 if combined.handler == 0x44D480 else 0)
                combined.amount = 0
                struct.pack_into("<2I", raw, 0xBC, combined.timer.counter, combined.timer.period)
                struct.pack_into(
                    "<3hBBh",
                    raw,
                    0x48,
                    combined.effect,
                    combined.effect_target,
                    combined.effect_step,
                    combined.amount,
                    combined.amount_target,
                    combined.amount_step,
                )
                raw[0x93] = combined.field_93
                raw[0x95] = combined.field_95
                struct.pack_into("<I", raw, 0x154, combined.handler)
                struct.pack_into("<3I", raw, 0xB0, MASK, descriptor.value, frame)
                struct.pack_into("<2I", raw, 0xCC, counter, period)
                o.cpu.mem_write(BOARD, bytes(raw))
                o.cpu.mem_write(0x5BD834, struct.pack("<I", elapsed))
                o.call(combined.handler, eax=BOARD)
                assert n.vertrix_block_chain_update(
                    c.byref(animation), frames, count, elapsed, c.byref(descriptor), c.byref(combined)
                )
                expected = bytearray(raw)
                struct.pack_into("<I", expected, 0xBC, combined.timer.counter)
                struct.pack_into(
                    "<3hBBh",
                    expected,
                    0x48,
                    combined.effect,
                    combined.effect_target,
                    combined.effect_step,
                    combined.amount,
                    combined.amount_target,
                    combined.amount_step,
                )
                expected[0x93] = combined.field_93
                expected[0x95] = combined.field_95
                struct.pack_into("<I", expected, 0x154, combined.handler)
                struct.pack_into("<I", expected, 0xB4, descriptor.value)
                struct.pack_into("<I", expected, 0xB8, animation.frame)
                struct.pack_into("<I", expected, 0xCC, animation.timer.counter)
                assert bytes(expected) == bytes(o.cpu.mem_read(BOARD, len(raw))), (case, "whole normal block")
                prior = bytes(animation), descriptor.value, bytes(combined)
                assert (
                    not n.vertrix_block_chain_update(
                        c.byref(animation), frames, count - 1, 16, c.byref(descriptor), c.byref(combined)
                    )
                    and (bytes(animation), descriptor.value, bytes(combined)) == prior
                )
                assert not n.vertrix_block_chain_update(None, frames, count, 16, c.byref(descriptor), c.byref(combined))
    report = {
        "status": "passed",
        "cases": 3072,
        "linked_resources": linked,
        "scope": "Eight complete original 0x44d1e0/0x44d250/0x44d2c0/0x44d480/0x44d4f0/0x44d7d0/0x44d840/0x44dc80 handlers including animation, primary timer, byte/word transitions, handler sequencing, flags and frame binding, with no routine hooks. Whole block state matches direct and one/two-level linked resource tables. Native receives independently resolved descriptor order; does not implement resource graph construction, actual VF actor binding or complete object runtime/game.",
    }
    (a.build_dir / "block-chain-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
