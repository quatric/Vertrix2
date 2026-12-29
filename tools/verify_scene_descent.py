"""Compare pixel descent and object locking with actual original instructions."""

import argparse, ctypes as c, json, random, struct, subprocess
from pathlib import Path
from original import Original, BOARD
from verify_scene import Scene
from verify_scene_frame import Object as FrameObject
from verify_scene_layout import Resolver
from verify_object_list import Visit
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EDX


class Object(c.Structure):
    _fields_ = FrameObject._fields_ + [("field_93", c.c_uint8), ("field_4e", c.c_uint8), ("effect", c.c_uint16)]


class Piece(c.Structure):
    _fields_ = [("handle", c.c_uint32), ("children", c.c_uint32 * 3), ("x", c.c_int16), ("y", c.c_int16)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("executable", type=Path)
    p.add_argument("--build-dir", type=Path, required=True)
    a = p.parse_args()
    a.build_dir.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "source"
    lib = a.build_dir.resolve() / "lock.dylib"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            *[str(source / name) for name in ("scene_descent.c", "scene_lock.c", "collision.c", "board.c")],
            "-o",
            str(lib),
        ],
        check=True,
    )
    n = c.CDLL(str(lib))
    n.vertrix_scene_descent.argtypes = [
        c.POINTER(Scene),
        c.POINTER(Piece),
        c.c_int16,
        c.c_int16,
        c.c_uint32,
        Resolver,
        Visit,
        c.c_void_p,
        c.POINTER(c.c_uint32),
    ]
    o = Original(a.executable)
    o.cpu.mem_map(0x900000, 0x10000)
    o.cpu.mem_write(0x700100, b"\xc3")
    o.cpu.mem_write(0x709000, struct.pack("<I", 0x700100))
    piece_handle = 0x900000
    children = [0x900200, 0x900400, 0x900600]
    objects = {h: Object() for h in children}
    actor = Object()
    piece = None
    original_events = []
    native_events = []

    @Resolver
    def resolve(handle, context):
        return (
            c.addressof(actor)
            if handle == piece_handle
            else c.addressof(objects[handle])
            if handle in objects
            else None
        )

    @Visit
    def visit(handle, destroy, context):
        native_events.append((handle, destroy, tuple(piece.children)))

    def original_visit(cpu, address, size, context):
        original_events.append(
            (
                cpu.reg_read(UC_X86_REG_EAX),
                cpu.reg_read(UC_X86_REG_EDX),
                struct.unpack("<3I", cpu.mem_read(piece_handle + 0x15C, 12)),
            )
        )

    o.cpu.hook_add(UC_HOOK_CODE, original_visit, begin=0x700100, end=0x700100)
    rng = random.Random(0x431C60)
    destructions = transfers = 0
    cases = 2048
    original_executions = compared_cases = object_comparisons = 0
    positive_pixel_cases = 0
    for case in range(cases):
        scene = Scene()
        scene.active = piece_handle
        ox = rng.randrange(0, 2001)
        oy = rng.randrange(0, 2001)
        col = rng.randrange(5)
        top = rng.randrange(-3, 11)
        x = ox + col * 24 + rng.randrange(24)
        y = oy + top * 24 + rng.randrange(24)
        piece = Piece(piece_handle, (c.c_uint32 * 3)(*children), x, y)
        actor.x = x
        actor.y = y
        pixels = rng.randrange(601)
        failed = c.c_uint32(rng.getrandbits(32))
        raw = bytearray(0xD00)
        struct.pack_into("<I", raw, 0xBD8, failed.value)
        struct.pack_into("<h", raw, 14, ox)
        struct.pack_into("<h", raw, 22, oy)
        struct.pack_into("<I", raw, 0xA60, piece_handle)
        for i in range(65):
            scene.slots[i] = rng.choice([0, 0x900800])
            struct.pack_into("<I", raw, 0x220 + i * 4, scene.slots[i])
        initial = []
        for handle, obj in objects.items():
            data = bytearray(rng.randbytes(512))
            obj.field_93 = data[0x93]
            obj.field_4e = data[0x4E]
            obj.effect = struct.unpack_from("<H", data, 0x48)[0]
            struct.pack_into("<I", data, 0x158, 0x709000)
            initial.append(bytes(data))
            o.cpu.mem_write(handle, bytes(data))
        assert len(initial) == len(objects)
        record = bytearray(512)
        struct.pack_into("<h", record, 14, x)
        struct.pack_into("<h", record, 22, y)
        struct.pack_into("<I", record, 0x158, 0x709000)
        struct.pack_into("<3I", record, 0x15C, *children)
        o.cpu.mem_write(piece_handle, bytes(record))
        o.cpu.mem_write(BOARD, bytes(raw))
        original_events.clear()
        native_events.clear()
        positive_pixel_cases += bool(pixels)
        if pixels:
            o.call(0x42FC2D, ecx=BOARD, edx=pixels, ebx=pixels, stop=0x42FC56)
            original_executions += 1
        assert n.vertrix_scene_descent(
            c.byref(scene), c.byref(piece), ox, oy, pixels, resolve, visit, None, c.byref(failed)
        )
        assert scene.active == struct.unpack("<I", o.cpu.mem_read(BOARD + 0xA60, 4))[0]
        assert failed.value == struct.unpack("<I", o.cpu.mem_read(BOARD + 0xBD8, 4))[0]
        assert piece.y == actor.y == struct.unpack("<h", o.cpu.mem_read(piece_handle + 22, 2))[0], (
            case,
            "pixel position",
        )
        assert native_events == original_events, (case, "destruction/ownership")
        assert tuple(piece.children) == struct.unpack("<3I", o.cpu.mem_read(piece_handle + 0x15C, 12))
        assert list(scene.slots[:65]) == list(struct.unpack("<65I", o.cpu.mem_read(BOARD + 0x220, 260)))
        for index, (handle, obj) in enumerate(objects.items()):
            data = bytearray(initial[index])
            data[0x93] = obj.field_93
            data[0x4E] = obj.field_4e
            struct.pack_into("<H", data, 0x48, obj.effect)
            assert bytes(data) == bytes(o.cpu.mem_read(handle, 512)), (case, hex(handle), "block metadata")
            object_comparisons += 1
        compared_cases += 1
        destructions += len(native_events)
        transfers += sum(h in scene.slots[:65] for h in children)
        assert not n.vertrix_scene_descent(None, c.byref(piece), 0, 0, 1, resolve, visit, None, c.byref(failed))
    assert compared_cases == cases, (compared_cases, cases)
    assert original_executions == positive_pixel_cases, (original_executions, positive_pixel_cases)
    assert object_comparisons == cases * len(objects)
    report = {
        "status": "passed",
        "cases": cases,
        "compared_cases": compared_cases,
        "original_executions": original_executions,
        "object_comparisons": object_comparisons,
        "transferred_blocks": transfers,
        "destructor_calls": destructions,
        "scope": "Original 0x42fc2d..0x42fc56/0x42fe81 pixel loop, actual downward probe and complete object lock; only virtual destructors captured. Cell handles, ownership observed at each destructor, child clearing, active clearing, lock result and whole block records match. Actual object destructors, timer/scene composition and complete game remain unfinished.",
    }
    (a.build_dir / "scene-descent-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
