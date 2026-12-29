"""Compare both complete block scale transition handlers."""

import argparse, ctypes as c, json, random, struct, subprocess
from pathlib import Path
from original import Original, BOARD, MASK
from verify_animation import Animation
from verify_timer import Timer


class Motion(c.Structure):
    _fields_ = [
        ("timer", Timer),
        ("current", c.c_int32),
        ("target", c.c_int32),
        ("step", c.c_int32),
        ("effect", c.c_int16),
        ("effect_target", c.c_int16),
        ("effect_step", c.c_int16),
        ("amount", c.c_uint8),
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
                    "block_scale.c",
                    "dword_transition.c",
                    "block_update.c",
                    "animation.c",
                    "timer.c",
                    "actor_storage.c",
                )
            ],
            "-o",
            str(lib),
        ],
        check=True,
    )
    n = c.CDLL(str(lib))
    n.vertrix_block_scale_update.argtypes = [
        c.POINTER(Animation),
        c.POINTER(c.c_uint32),
        c.c_size_t,
        c.c_uint32,
        c.POINTER(c.c_uint32),
        c.POINTER(Motion),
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
            signed = lambda: rng.randrange(-2147483648, 2147483648)
            motion = Motion(
                Timer(rng.getrandbits(32), rng.choice([0, 1, 100, 0xFFFFFFFF])),
                signed(),
                signed(),
                signed(),
                rng.randrange(-32768, 32768),
                rng.randrange(-32768, 32768),
                rng.randrange(-32768, 32768),
                rng.randrange(256),
                rng.randrange(256),
                rng.choice([0x44CE80, 0x44CFD0, 0x44D330, 0x44D3A0, 0x44D5F0, 0x44D660]),
            )
            if case % 4 == 0:
                motion.current = 100 if motion.handler in (0x44D330, 0x44D3A0) else motion.target
                struct.pack_into("<2I", raw, 0xBC, motion.timer.counter, motion.timer.period)
                struct.pack_into("<3i", raw, 0x58, motion.current, motion.target, motion.step)
                struct.pack_into("<3h", raw, 0x48, motion.effect, motion.effect_target, motion.effect_step)
                raw[0x4E] = motion.amount
                raw[0x95] = motion.field_95
                struct.pack_into("<I", raw, 0x154, motion.handler)
                struct.pack_into("<3I", raw, 0xB0, MASK, descriptor.value, frame)
                struct.pack_into("<2I", raw, 0xCC, counter, period)
                o.cpu.mem_write(BOARD, bytes(raw))
                o.cpu.mem_write(0x5BD834, struct.pack("<I", elapsed))
                o.call(motion.handler, eax=BOARD)
                assert n.vertrix_block_scale_update(
                    c.byref(animation), frames, count, elapsed, c.byref(descriptor), c.byref(motion)
                )
                expected = bytearray(raw)
                struct.pack_into("<I", expected, 0xBC, motion.timer.counter)
                struct.pack_into("<3i", expected, 0x58, motion.current, motion.target, motion.step)
                struct.pack_into("<3h", expected, 0x48, motion.effect, motion.effect_target, motion.effect_step)
                expected[0x4E] = motion.amount
                expected[0x95] = motion.field_95
                struct.pack_into("<I", expected, 0x154, motion.handler)
                struct.pack_into("<I", expected, 0xB4, descriptor.value)
                struct.pack_into("<I", expected, 0xB8, animation.frame)
                struct.pack_into("<I", expected, 0xCC, animation.timer.counter)
                assert bytes(expected) == bytes(o.cpu.mem_read(BOARD, len(raw))), (case, "whole normal block")
                prior = bytes(animation), descriptor.value, bytes(motion)
                assert (
                    not n.vertrix_block_scale_update(
                        c.byref(animation), frames, count - 1, 16, c.byref(descriptor), c.byref(motion)
                    )
                    and (bytes(animation), descriptor.value, bytes(motion)) == prior
                )
                assert not n.vertrix_block_scale_update(None, frames, count, 16, c.byref(descriptor), c.byref(motion))
    report = {
        "status": "passed",
        "cases": 3072,
        "linked_resources": linked,
        "scope": "Six complete original 0x44ce80/0x44cfd0/0x44d330/0x44d3a0/0x44d5f0/0x44d660 handlers including animation, primary timer, signed dword transition 0x4ad6e0, phase switching and frame binding, with no routine hooks. Whole block state matches direct and one/two-level linked resource tables. Native receives independently resolved descriptor order; does not implement resource graph construction, actual VF actor binding or complete object runtime/game.",
    }
    (a.build_dir / "block-scale-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
