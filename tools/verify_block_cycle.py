"""Compare complete original fade-to-cycle block handlers."""

import argparse, ctypes as c, json, random, struct, subprocess
from pathlib import Path
from original import Original, BOARD, MASK
from verify_animation import Animation
from verify_timer import Timer
from verify_rotation import Trace

fields = [
    ("current", c.c_int32, 128, "i"),
    ("step", c.c_int32, 136, "i"),
    ("field_94", c.c_uint8, 148, "B"),
    ("handler", c.c_uint32, 340, "I"),
    ("target", c.c_int32, 132, "i"),
    ("field_8c", c.c_uint8, 140, "B"),
]


class Cycle(c.Structure):
    _fields_ = [("timer", Timer)] + [(name, typ) for name, typ, offset, fmt in fields]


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
                    "block_cycle.c",
                    "block_update.c",
                    "animation.c",
                    "timer.c",
                    "dword_transition.c",
                    "actor_storage.c",
                )
            ],
            "-o",
            str(lib),
        ],
        check=True,
    )
    n = c.CDLL(str(lib))
    n.vertrix_block_cycle_update.argtypes = [
        c.POINTER(Animation),
        c.POINTER(c.c_uint32),
        c.c_size_t,
        c.c_uint32,
        c.POINTER(c.c_uint32),
        c.POINTER(Cycle),
        c.POINTER(Trace),
    ]
    o = Original(a.executable)
    rng = random.Random(0x44DE20)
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
        counter = rng.randrange(17) * (period or 1)
        elapsed = rng.randrange(17) * (period or 1)
        frame = rng.randrange(count)
        animation = Animation(Timer(counter, period), frame, count)
        frames = (c.c_uint32 * count)(*resolved)
        descriptor = c.c_uint32(rng.getrandbits(32))
        raw = bytearray(rng.randbytes(0x160))
        struct.pack_into("<2I", raw, 0xBC, rng.randrange(65), rng.randrange(17))
        struct.pack_into("<h", raw, 0x24, rng.randrange(360))
        struct.pack_into("<h", raw, 0x28, rng.choice([0, -15, 1, 15]))
        raw[0x44] = rng.randrange(17)
        raw[0x91] = rng.randrange(2)
        struct.pack_into("<I", raw, 0x154, [0x44F390, 0x44F3E0, 0x44F430][case % 3])
        state = Cycle(
            Timer(*struct.unpack_from("<2I", raw, 0xBC)),
            *[struct.unpack_from("<" + fmt, raw, offset)[0] for name, typ, offset, fmt in fields],
        )
        trace = Trace(rng.getrandbits(32), rng.getrandbits(32))
        globals_address = 0x5BB5CC if state.handler == 0x44F390 else 0x5BB5D4
        o.cpu.mem_write(globals_address, struct.pack("<2I", trace.unwrapped, trace.iterations))
        struct.pack_into("<3I", raw, 0xB0, MASK, descriptor.value, frame)
        struct.pack_into("<2I", raw, 0xCC, counter, period)
        o.cpu.mem_write(BOARD, bytes(raw))
        o.cpu.mem_write(0x5BD834, struct.pack("<I", elapsed))
        o.call(state.handler, eax=BOARD)
        assert n.vertrix_block_cycle_update(
            c.byref(animation), frames, count, elapsed, c.byref(descriptor), c.byref(state), c.byref(trace)
        )
        expected = bytearray(raw)
        struct.pack_into("<I", expected, 0xBC, state.timer.counter)
        for name, typ, offset, fmt in fields:
            struct.pack_into("<" + fmt, expected, offset, getattr(state, name))
        struct.pack_into("<I", expected, 0xB4, descriptor.value)
        struct.pack_into("<I", expected, 0xB8, animation.frame)
        struct.pack_into("<I", expected, 0xCC, animation.timer.counter)
        assert bytes(expected) == bytes(o.cpu.mem_read(BOARD, len(raw))), (case, "whole normal block")
        assert (trace.unwrapped, trace.iterations) == struct.unpack("<2I", o.cpu.mem_read(globals_address, 8))
        prior = bytes(animation), descriptor.value
        assert (
            not n.vertrix_block_cycle_update(
                c.byref(animation), frames, count - 1, 16, c.byref(descriptor), c.byref(state), c.byref(trace)
            )
            and (bytes(animation), descriptor.value) == prior
        )
        assert not n.vertrix_block_cycle_update(
            None, frames, count, 16, c.byref(descriptor), c.byref(state), c.byref(trace)
        )
    report = {
        "status": "passed",
        "cases": 3072,
        "linked_resources": linked,
        "scope": "Complete original 0x44f390/0x44f3e0/0x44f430 whole-object comparison without hooks, including signed wrapping, modulus255, cycle traces, pre-tick flag and frame binding. Gameplay construction remains incomplete.",
    }
    (a.build_dir / "block-cycle-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
