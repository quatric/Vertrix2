"""Compare the original text rebuild 0x4b4790 with the native recovery."""

import argparse
import ctypes as c
import json
import random
import struct
from pathlib import Path

from original import Original, STACK
from oracle_kit import Pool, Resolve, Stubs, build

U = c.c_uint32
SIZE = 0x200
CALLEES = {
    0x4CA280: 0,
    0x4CA070: 0,
    0x4CDB70: 0,
    0x4CDAF0: 0,
    0x4CA310: 0,
    0x4CA210: 0,
    0x4CA430: 2,
    0x4CA4A0: 4,
    0x4CA370: 0,
    0x4CDA10: 0,
    0x4CDA12: 0,
}


class Site(c.Structure):
    _fields_ = (
        [
            (name, U)
            for name in (
                "target",
                "eax",
                "edx",
                "ebx",
                "ecx",
                "stack",
                "stack_next",
                "stack_third",
                "out_ebx",
                "out_ecx",
            )
        ]
        + [("rest%d" % i, U) for i in range(14)]
        + [("out_value", U)]
    )


Call = c.CFUNCTYPE(U, c.POINTER(Site), c.c_void_p)


class Calls(c.Structure):
    _fields_ = [("call", Call), ("context", c.c_void_p)]


class Services(c.Structure):
    _fields_ = [
        ("resolve", Resolve),
        ("allocate", c.c_void_p),
        ("draw", c.c_void_p),
        ("range", c.c_void_p),
        ("context", c.c_void_p),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--cases", type=int, default=2048)
    args = parser.parse_args()
    n = build(args.build_dir, "text-insert", ["list_text.c", "rtl_glue.c", "call_glue.c", "actor_storage.c"])
    n.vertrix_object_text_insert.argtypes = [c.POINTER(Calls), c.POINTER(Services), U, U, U, c.POINTER(U)]
    n.vertrix_object_text_insert.restype = c.c_int
    original = Original(args.executable)
    cpu = original.cpu
    rng = random.Random(0x4B4790)
    pool = Pool(cpu, 3, SIZE)
    returns, native_log, replay = [], [], []

    def handler(address, eax, edx, ebx, ecx, stack):
        if address == 0x4CA310:
            cpu.mem_write(eax, struct.pack("<I", edx))
        returns.append(rng.getrandbits(32))
        return returns[-1]

    stubs = Stubs(cpu, handler)
    for address, count in CALLEES.items():
        stubs.add(address, count)

    @Call
    def call(site, context):
        s = site.contents
        native_log.append(
            (s.target, s.eax, s.edx, s.ebx, s.ecx)
            + ((s.stack, s.stack_next, s.stack_third, s.rest0)[: {0x4CA430: 2, 0x4CA4A0: 4}.get(s.target, 0)])
        )
        return replay.pop(0)

    calls = Calls(call, None)
    services = Services(pool.resolve)
    totals = {}
    for case in range(args.cases):
        pool.fill(rng)
        obj, parent, text = pool.handles
        length = rng.randrange(0, 8)
        blob = bytes(rng.randrange(1, 255) for _ in range(length)) + b"\0" * (SIZE - length)
        cursor = rng.choice([length - 1, length - 1, rng.randrange(0, 12)]) & 0xFFFFFFFF
        data = bytearray(cpu.mem_read(obj, SIZE))
        struct.pack_into("<I", data, 0x160, parent)
        struct.pack_into("<I", data, 0x170, cursor)
        struct.pack_into("<I", data, 0x178, rng.choice([length, length, rng.randrange(0, 12)]))
        value = rng.getrandbits(32)
        pdata = bytearray(cpu.mem_read(parent, SIZE))
        struct.pack_into("<I", pdata, 0x15C, text)
        for handle, buf in ((obj, data), (parent, pdata), (text, blob)):
            cpu.mem_write(handle, bytes(buf))
            c.memmove(pool.buffers[handle], bytes(buf), SIZE)
        stubs.log.clear()
        returns.clear()
        native_log.clear()
        original.call(0x4B4790, eax=obj, ebx=rng.getrandbits(32), ecx=rng.getrandbits(32), edx=value)
        replay[:] = list(returns)
        result = U()
        assert n.vertrix_object_text_insert(
            c.byref(calls), c.byref(services), STACK - 4, obj, value, c.byref(result)
        ), case
        assert native_log == stubs.log, (case, native_log[:4], stubs.log[:4])
        assert not replay and pool.same(), (case, pool.diff())
        key = "full" if native_log and native_log[-1][0] == 0x4CA210 else "inserted"
        totals[key] = totals.get(key, 0) + 1
    report = {
        "status": "passed",
        "complete_original_executions": {"0x4b4790": totals},
        "scope": "The routine executes completely in the original with the string runtime "
        "stubbed and logged (0x4ca310 storing its assignment); every callee call "
        "and every pool object compare.",
    }
    (args.build_dir / "text-insert-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
