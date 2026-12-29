"""Compare complete complete rotating block handler."""

import argparse, ctypes as c, json, random, struct, subprocess
from pathlib import Path
from original import Original, BOARD, MASK
from verify_animation import Animation
from verify_timer import Timer
from verify_rotation import Trace
from verify_rotation_tables import Tables

fields = [
    ("origin_x", c.c_int16, 8, "h"),
    ("origin_y", c.c_int16, 10, "h"),
    ("x", c.c_int16, 14, "h"),
    ("target_x", c.c_int16, 16, "h"),
    ("step_x", c.c_int16, 18, "h"),
    ("y", c.c_int16, 22, "h"),
    ("target_y", c.c_int16, 24, "h"),
    ("step_y", c.c_int16, 26, "h"),
    ("angle", c.c_int16, 36, "h"),
    ("rotation_step", c.c_int16, 40, "h"),
    ("mode", c.c_uint8, 68, "B"),
    ("mode_target", c.c_uint8, 69, "B"),
    ("mode_step", c.c_int16, 70, "h"),
    ("current", c.c_int32, 88, "i"),
    ("target", c.c_int32, 92, "i"),
    ("step", c.c_int32, 96, "i"),
    ("parameter_64", c.c_uint32, 100, "I"),
    ("parameter_6c", c.c_uint32, 108, "I"),
    ("effect_target", c.c_int16, 74, "h"),
    ("effect_step", c.c_int16, 76, "h"),
    ("field_95", c.c_uint8, 149, "B"),
    ("handler", c.c_uint32, 340, "I"),
    ("radius_target", c.c_int32, 104, "i"),
    ("effect", c.c_int16, 72, "h"),
    ("field_94", c.c_uint8, 148, "B"),
    ("stage", c.c_uint8, 82, "B"),
    ("amount", c.c_uint8, 78, "B"),
    ("field_93", c.c_uint8, 147, "B"),
]


class Orbit(c.Structure):
    _fields_ = [("timer", Timer)] + [(name, typ) for name, typ, offset, fmt in fields]


class Context(c.Structure):
    _fields_ = [
        ("tables", c.POINTER(Tables)),
        ("width", c.c_uint16),
        ("height", c.c_uint16),
        ("screen_override", c.c_uint8),
        ("screen_unscaled", c.c_uint8),
        ("screen_mode", c.c_uint8),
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
                    "block_orbit.c",
                    "block_update.c",
                    "animation.c",
                    "timer.c",
                    "rotation.c",
                    "rotation_tables.c",
                    "vf.c",
                    "byte_transition.c",
                    "word_transition.c",
                    "dword_transition.c",
                    "render_geometry.c",
                    "surface.c",
                    "render_dispatch.c",
                    "actor_storage.c",
                )
            ],
            "-o",
            str(lib),
        ],
        check=True,
    )
    n = c.CDLL(str(lib))
    n.vertrix_block_orbit_update.argtypes = [
        c.POINTER(Animation),
        c.POINTER(c.c_uint32),
        c.c_size_t,
        c.c_uint32,
        c.POINTER(c.c_uint32),
        c.POINTER(Orbit),
        c.POINTER(Trace),
        c.POINTER(Context),
    ]
    o = Original(a.executable)
    rng = random.Random(0x44DE20)
    linked = 0
    o.call(0x4B9050)
    assets = Path(a.executable).resolve().parent.parent / "assets/table"
    sine = (assets / "sin.tab").read_bytes()
    cosine = (assets / "cos.tab").read_bytes()
    tables = Tables(
        (c.c_int32 * 360)(*struct.unpack("<360i", sine)), (c.c_int32 * 360)(*struct.unpack("<360i", cosine)), 1
    )
    o.cpu.mem_write(0x598DFC, sine)
    o.cpu.mem_write(0x59939C, cosine)

    def node(address, count, kind, frames=0, children=0, indices=0):
        o.cpu.mem_write(address, struct.pack("<6I", frames, count, 0, children, indices, kind))

    for case in range(2048):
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
        struct.pack_into("<2I", raw, 0xBC, rng.randrange(65), rng.randrange(17))
        struct.pack_into("<h", raw, 0x24, rng.randrange(360))
        struct.pack_into("<h", raw, 0x28, rng.choice([0, -15, 1, 15]))
        raw[0x44] = rng.randrange(17)
        raw[0x91] = rng.randrange(2)
        struct.pack_into("<I", raw, 0x154, 0x44DE20 if case < 64 or case % 2 == 0 else 0x44DFB0)
        context = Context(
            c.pointer(tables),
            rng.randrange(65536),
            rng.randrange(65536),
            raw[0x91],
            rng.randrange(2),
            rng.randrange(17),
        )
        if case < 64:
            elapsed = 0
            context.width = context.height = 24
            context.screen_override = 1
            context.screen_unscaled = 1
            raw[0x91] = 1
            raw[0x44] = 11
            struct.pack_into("<2h", raw, 8, 0, 12)
            struct.pack_into("<h", raw, 14, 36)
            struct.pack_into("<h", raw, 18, 0)
            struct.pack_into("<h", raw, 22, 0)
            struct.pack_into("<h", raw, 26, 0)
            struct.pack_into("<h", raw, 36, 0)
            struct.pack_into("<h", raw, 40, 0)
            struct.pack_into("<2I", raw, 0xBC, 1, 1)
            struct.pack_into("<3i", raw, 0x58, 0, case % 2, 0)
        o.cpu.mem_write(0x805000, struct.pack("<3I", 0, context.width, context.height) + bytes(28))
        descriptor.value = 0x805000
        o.cpu.mem_write(0x544070, struct.pack("<I", 0x809000))
        o.cpu.mem_write(0x809220, bytes([context.screen_unscaled, context.screen_mode]))
        state = Orbit(
            Timer(*struct.unpack_from("<2I", raw, 0xBC)),
            *[struct.unpack_from("<" + fmt, raw, offset)[0] for name, typ, offset, fmt in fields],
        )
        trace = Trace(rng.getrandbits(32), rng.getrandbits(32))
        o.cpu.mem_write(0x5BB5F8, struct.pack("<I", trace.iterations))
        o.cpu.mem_write(0x5BB5F4, struct.pack("<I", trace.unwrapped))
        struct.pack_into("<3I", raw, 0xB0, MASK, descriptor.value, frame)
        struct.pack_into("<2I", raw, 0xCC, counter, period)
        o.cpu.mem_write(BOARD, bytes(raw))
        o.cpu.mem_write(0x5BD834, struct.pack("<I", elapsed))
        o.call(state.handler, eax=BOARD)
        assert n.vertrix_block_orbit_update(
            c.byref(animation),
            frames,
            count,
            elapsed,
            c.byref(descriptor),
            c.byref(state),
            c.byref(trace),
            c.byref(context),
        )
        if case < 64:
            assert state.handler == (0x44DFB0 if case % 2 else 0x44C860)
        expected = bytearray(raw)
        struct.pack_into("<I", expected, 0xBC, state.timer.counter)
        for name, typ, offset, fmt in fields:
            struct.pack_into("<" + fmt, expected, offset, getattr(state, name))
        struct.pack_into("<I", expected, 0xB4, descriptor.value)
        struct.pack_into("<I", expected, 0xB8, animation.frame)
        struct.pack_into("<I", expected, 0xCC, animation.timer.counter)
        assert bytes(expected) == bytes(o.cpu.mem_read(BOARD, len(raw))), (case, "whole normal block")
        assert (trace.iterations, trace.unwrapped) == (
            struct.unpack("<I", o.cpu.mem_read(0x5BB5F8, 4))[0],
            struct.unpack("<I", o.cpu.mem_read(0x5BB5F4, 4))[0],
        )
        prior = bytes(animation), descriptor.value
        assert (
            not n.vertrix_block_orbit_update(
                c.byref(animation),
                frames,
                count - 1,
                16,
                c.byref(descriptor),
                c.byref(state),
                c.byref(trace),
                c.byref(context),
            )
            and (bytes(animation), descriptor.value) == prior
        )
        assert not n.vertrix_block_orbit_update(
            None, frames, count, 16, c.byref(descriptor), c.byref(state), c.byref(trace), c.byref(context)
        )
    report = {
        "status": "passed",
        "cases": 2048,
        "focused_handoffs": 64,
        "linked_resources": linked,
        "scope": "Actual complete original 0x44de20 and 0x44dfb0 including rotation, original table coordinates, measurement, word/mode/dword transitions, handoff initialization and frame binding, with no routine hooks. Whole block state matches direct and one/two-level linked resource tables. Native receives independently resolved descriptor order; does not implement resource graph construction, actual VF actor binding or complete object runtime/game.",
    }
    (a.build_dir / "block-orbit-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
