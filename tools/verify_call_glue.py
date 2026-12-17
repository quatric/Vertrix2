"""Compare the original thin call-through wrappers with the native recovery."""

import argparse
import ctypes as c
import json
import random
import struct
from pathlib import Path

from original import Original, STACK
from unicorn import UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ
from unicorn.x86_const import UC_X86_REG_ESI, UC_X86_REG_EDX, UC_X86_REG_EBX, UC_X86_REG_ECX
from oracle_kit import Stubs, build

U = c.c_uint32
OBJECT = 0x808000
OBJECT_SIZE = 0x40
STRING = 0x808200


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


CALLEES = {
    0x4AE010: 0,
    0x418820: 0,
    0x4177B0: 0,
    0x4CEA15: 0,
    0x476160: 0,
    0x476480: 0,
    0x476720: 0,
    0x487640: 0,
    0x487750: 1,
    0x45F0C0: 0,
    0x45F1E0: 0,
    0x425DE0: 0,
    0x43F420: 0,
    0x4EA190: 0,
    0x4B6200: 0,
    0x475800: 0,
    0x4CA370: 0,
    0x4759E0: 0,
    0x475B80: 2,
    0x40EEA0: 0,
    0x40ADC0: 0,
    0x4D8950: 0,
    0x45FA70: 0,
    0x45FAB0: 0,
    0x4877F0: 0,
    0x47CD60: 0,
    0x483ED0: 0,
    0x4D74A6: 0,
    0x4D81FE: 0,
    0x4D74D1: 0,
    0x4D8177: 0,
    0x4D67A8: 0,
    0x4C9E2F: 0,
    0x4D6768: 0,
    0x4DB507: 0,
    0x4EB652: 0,
    0x4EB892: 0,
    0x440610: 1,
    0x440990: 4,
    0x4CA710: 0,
    0x40ADD0: 0,
    0x40AD50: 0,
    0x4EB5C0: 0,
    0x40AC10: 0,
    0x40AC20: 0,
    0x472D50: 0,
    0x4CA000: 0,
    0x4ABD70: 0,
    0x4AC8F0: 0,
    0x4AC7D0: 0,
    0x475C80: 0,
    0x476480: 0,
    0x4776A0: 0,
    0x40EF00: 0,
    0x4EC1A0: 0,
    0x482640: 0,
    0x4D9060: 2,
    0x40EF40: 0,
    0x40EDE0: 0,
    0x40EE30: 0,
    0x46B810: 0,
    0x475AF0: 0,
    0x475790: 1,
    0x475DA0: 0,
    0x476140: 0,
    0x40EE60: 0,
    0x47E7D0: 0,
    0x47FD70: 0,
    0x48A930: 0,
    0x4CA600: 0,
    0x4E7EB0: 0,
    0x4EBCE8: 0,
    0x4EBE60: 0,
    0x40A890: 0,
    0x40A800: 0,
    0x40AB20: 0,
    0x487A20: 0,
    0x48D630: 0,
    0x4E7C90: 0,
    0x487710: 0,
    0x40ACA0: 0,
    0x47F190: 0,
    0x479D70: 0,
    0x476120: 0,
    0x482B30: 0,
}


def verify_gate_dispatch_full(n, args):
    original = Original(args.executable)
    cpu = original.cpu
    BASE, SIZE = 0x532A80, 0x40
    Read = c.CFUNCTYPE(c.c_int, U, c.c_uint, c.POINTER(U), c.c_void_p)
    Write = c.CFUNCTYPE(c.c_int, U, c.c_uint, U, c.c_void_p)
    n.vertrix_gate_dispatch_call_full.argtypes = [c.POINTER(Calls), U, U, Read, Write, c.c_void_p]
    n.vertrix_gate_dispatch_call_full.restype = U
    rng = random.Random(0x41D5B0)
    host = bytearray(SIZE)
    original_reads, original_writes, native_reads, native_writes = [], [], [], []
    native_calls, original_observed, native_observed, errors = [], [], [], []
    mode = 0
    tokens = []
    probe = changed_value = 0
    failed_read = None

    def track_read(cpu, access, address, width, value, context):
        original_reads.append((address, width, int.from_bytes(cpu.mem_read(address, width), "little")))

    def track_write(cpu, access, address, width, value, context):
        original_writes.append((address, width, value & 0xFFFFFFFF))

    cpu.hook_add(UC_HOOK_MEM_READ, track_read, begin=BASE, end=BASE + SIZE - 1)
    cpu.hook_add(UC_HOOK_MEM_WRITE, track_write, begin=BASE, end=BASE + SIZE - 1)

    def callback_writes(index):
        if index == 0:
            return [(0x532A8C, 0 if mode in (0, 2, 5) else 1), (0x532AA4, changed_value)]
        if index == 1:
            return [(0x532A8C, 1), (0x532AB4, tokens[1])]
        return [(0x532AA4, tokens[2])]

    def handler(address, eax, edx, ebx, ecx, stack):
        index = len(stubs.log) - 1
        if index == 2:
            original_observed.append(int.from_bytes(cpu.mem_read(0x532AB4, 4), "little"))
        for at, value in callback_writes(index):
            cpu.mem_write(at, struct.pack("<I", value))
        return probe if address == 0x4177B0 else tokens[index]

    stubs = Stubs(cpu, handler)
    stubs.add(0x418820)
    stubs.add(0x4177B0)

    @Call
    def call(site, context):
        x = site.contents
        index = len(native_calls)
        native_calls.append((x.target, x.eax, x.edx, x.ebx, x.ecx))
        if index >= 3:
            errors.append(("extra_callback", index))
            return 0
        if index == 2:
            native_observed.append(int.from_bytes(host[0x34:0x38], "little"))
        for at, value in callback_writes(index):
            host[at - BASE : at - BASE + 4] = value.to_bytes(4, "little")
        return probe if x.target == 0x4177B0 else tokens[index]

    @Read
    def read(address, width, value, context):
        if address == failed_read:
            return 0
        offset = address - BASE
        if width != 4 or not 0 <= offset <= SIZE - width:
            errors.append(("read", address, width))
            return 0
        value[0] = int.from_bytes(host[offset : offset + width], "little")
        native_reads.append((address, width, value[0]))
        return 1

    @Write
    def write(address, width, value, context):
        offset = address - BASE
        if width != 4 or not 0 <= offset <= SIZE - width:
            errors.append(("write", address, width))
            return 0
        native_writes.append((address, width, value))
        host[offset : offset + width] = value.to_bytes(width, "little")
        return 1

    runtime = Calls(call, None)
    branch_counts = {"gate_blocked": 0, "probe_none": 0, "second_dispatch": 0}
    seen_bytes = set()
    live_gate_changes = live_value_changes = 0
    callback_comparisons = 0
    for case in range(args.dispatch_cases):
        mode = case % 6
        memory = bytearray(rng.randbytes(SIZE))
        initial_gate = 1 if mode == 0 else 0
        initial_value = rng.getrandbits(32)
        struct.pack_into("<I", memory, 0xC, initial_gate)
        struct.pack_into("<I", memory, 0x24, initial_value)
        host = bytearray(memory)
        cpu.mem_write(BASE, bytes(memory))
        previous_exception = (0, 0xFFFFFFFF)[case] if case < 2 else rng.getrandbits(32)
        cpu.mem_write(0, struct.pack("<I", previous_exception))
        probe = (rng.getrandbits(24) << 8) | (case & 0xFF)
        changed_value = initial_value ^ 0xFFFFFFFF
        tokens = [rng.getrandbits(32) for _ in range(3)]
        object = rng.getrandbits(32)
        edx, ebx, ecx = (rng.getrandbits(32) for _ in range(3))
        original_reads.clear()
        original_writes.clear()
        native_reads.clear()
        native_writes.clear()
        stubs.log.clear()
        native_calls.clear()
        original_observed.clear()
        native_observed.clear()
        errors.clear()
        expected = original.call(0x41D5B0, eax=object, edx=edx, ebx=ebx, ecx=ecx)
        got = n.vertrix_gate_dispatch_call_full(c.byref(runtime), object, previous_exception, read, write, None)
        assert not errors, (case, errors)
        assert got == expected == previous_exception, (case, hex(got), hex(expected))
        assert host == bytes(cpu.mem_read(BASE, SIZE)), case
        assert native_calls == stubs.log, (case, native_calls, stubs.log)
        assert native_reads == original_reads, (case, native_reads, original_reads)
        assert native_writes == original_writes, (case, native_writes, original_writes)
        assert native_observed == original_observed, case
        assert int.from_bytes(cpu.mem_read(0, 4), "little") == previous_exception, case
        assert [cpu.reg_read(reg) for reg in (UC_X86_REG_EDX, UC_X86_REG_EBX, UC_X86_REG_ECX)] == [edx, ebx, ecx], case
        callback_comparisons += len(native_calls)
        live_gate_changes += initial_gate != (0 if mode in (0, 2, 5) else 1)
        if len(native_calls) == 1:
            branch_counts["gate_blocked"] += 1
        else:
            seen_bytes.add(probe & 0xFF)
            live_value_changes += changed_value != initial_value
            branch_counts["probe_none" if len(native_calls) == 2 else "second_dispatch"] += 1
    assert sum(branch_counts.values()) == args.dispatch_cases
    assert all(count > 0 for count in branch_counts.values())
    if args.dispatch_cases >= 1536:
        assert len(seen_bytes) == 256
    assert live_gate_changes > 0 and live_value_changes > 0
    null_read, null_write = Read(), Write()
    empty_runtime = Calls(Call(), None)
    missing = [
        (None, read, write),
        (c.byref(empty_runtime), read, write),
        (c.byref(runtime), null_read, write),
        (c.byref(runtime), read, null_write),
    ]
    for boundary, reader, writer in missing:
        before = bytes(host)
        native_calls.clear()
        assert n.vertrix_gate_dispatch_call_full(boundary, 0x801000, 0x12345678, reader, writer, None) == 0
        assert not native_calls and host == before
    failed_read = 0x532A8C
    mode = 0
    native_calls.clear()
    assert n.vertrix_gate_dispatch_call_full(c.byref(runtime), 0x801000, 0x12345678, read, write, None) == 0
    assert len(native_calls) == 1
    assert int.from_bytes(host[0xC:0x10], "little") == 0
    return {
        "complete_original_executions": args.dispatch_cases,
        "branch_counts": branch_counts,
        "exact_callback_register_comparisons": callback_comparisons,
        "live_gate_mutation_cases": live_gate_changes,
        "live_value_mutation_cases": live_value_changes,
        "distinct_probe_low_bytes": len(seen_bytes),
        "native_missing_boundary_rejections": len(missing),
        "native_late_read_failure_cases": 1,
        "scope": "Normal returns only: exact saved exception token, live global reads/writes, "
        "all callback input registers, 64 independent global bytes, callback mutations "
        "and restored original exception chain/caller registers. Exception unwinding is outside this boundary.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--cases", type=int, default=2048)
    parser.add_argument("--reset-cases", type=int, default=4096)
    parser.add_argument("--dispatch-cases", type=int, default=4096)
    args = parser.parse_args()
    n = build(args.build_dir, "call-glue", ["call_glue.c", "object_glue.c", "actor_storage.c", "table_queries.c"])
    P = c.POINTER(Calls)
    for name, types in (
        ("vertrix_resource_entry_call", [U, U]),
        ("vertrix_point_list_add", [U, c.c_uint16]),
        ("vertrix_point_list_conditional", [c.c_uint16, U]),
        ("vertrix_point_list_when_one", [U, U]),
        ("vertrix_resource_one_frame", [U, U]),
        ("vertrix_grid_cell_call", [U] * 6),
        ("vertrix_seven_steps", [U]),
        ("vertrix_object_set_table", [c.c_void_p, c.c_size_t, U]),
        ("vertrix_glyph_present", [U, U]),
        ("vertrix_forward_4ea190", []),
        ("vertrix_list_clear_call", [U]),
        ("vertrix_offset_call", [U, U, U]),
        ("vertrix_slot_call", [U, U]),
        ("vertrix_list_find_call", [U]),
        ("vertrix_when_flag_call", [U, U]),
        ("vertrix_list_reset_calls", [U, U, U, U]),
        ("vertrix_list_push_call", [U, U, U]),
        ("vertrix_slot_store_call", [U] * 5),
        ("vertrix_two_codes_call", [U]),
        ("vertrix_clear_each_call", [c.POINTER(U * 76), U]),
        ("vertrix_index_sweep_call", [U, U]),
        ("vertrix_fixed_codes_call", [U]),
        ("vertrix_slot_table_switch", [U, U, c.POINTER(U)]),
        ("vertrix_neighbour_calls", [U, U, U, U]),
        ("vertrix_edx_to_eax_call", [U, U, U, U]),
        ("vertrix_indexed_resource_call", [U, U, U, U]),
        ("vertrix_grid_array_call", [U, U, U]),
        ("vertrix_slot_table_reset", [U]),
        ("vertrix_two_step_call", [U]),
        ("vertrix_object_chain_member", [U, U]),
        ("vertrix_checked_calls", [U]),
        ("vertrix_flag_pair_call", [U]),
        ("vertrix_string_append_calls", [U, c.c_char_p, U]),
        ("vertrix_global_discard_call", [U]),
        ("vertrix_global_pair_call", [U, U, U]),
        ("vertrix_global_call", [U]),
        ("vertrix_module_reset_calls", [U]),
        ("vertrix_flagged_call", [U, U, U]),
        ("vertrix_forward_first_dword", [c.c_void_p, c.c_size_t]),
        ("vertrix_table_entry_call", [c.c_void_p, U]),
        ("vertrix_forward_call", [U]),
        ("vertrix_find_attribute_flag", [U, U]),
        ("vertrix_find_succeeded", [U, U]),
        ("vertrix_find_size_field", [U, U]),
        ("vertrix_scratch_pair_call", [U, U, U, U]),
        ("vertrix_offset_pair_call", [U, U, U, U]),
        ("vertrix_offset_pair_clamp_call", [U, U, U, U]),
        ("vertrix_slot_create_call", [U, U, U, c.c_void_p]),
        ("vertrix_slot_search_call", [U, U, U, U, c.c_void_p]),
        ("vertrix_text_append_call", [U, U, c.c_char_p, c.c_char_p]),
        ("vertrix_flagged_table_call", [U, c.c_int32, c.c_void_p, U]),
        ("vertrix_mode_switch_call", [U, c.c_void_p, U, U, U]),
        ("vertrix_guarded_call", [U, U, U, U, U, U, U]),
        ("vertrix_resource_pair_call", [U, U, U, U]),
    ):
        function = getattr(n, name)
        function.argtypes = [P] + types
        function.restype = U

    class Matcher(c.Structure):
        _fields_ = [("pattern", c.c_void_p), ("length", U), ("index", U)]

    n.vertrix_matcher_feed.argtypes = [P, c.POINTER(Matcher), U, c.c_uint8, U, U]
    n.vertrix_matcher_feed.restype = U
    n.vertrix_matcher_reset_full.argtypes = [c.POINTER(Matcher), U]
    n.vertrix_matcher_reset_full.restype = U

    class Out(c.Structure):
        _fields_ = [(name, U) for name in ("first_word", "second_word", "first_dword", "second_dword")]

    n.vertrix_corner_transform_call.argtypes = [P, U, U, U, U, U, U * 3, c.POINTER(Out)]
    n.vertrix_corner_transform_call.restype = None
    n.vertrix_object_scale_call.argtypes = [P, U, U, U, U, U]
    n.vertrix_object_scale_call.restype = U
    n.vertrix_step_toward_call.argtypes = [P, U, U, U, U]
    n.vertrix_step_toward_call.restype = U
    n.vertrix_curve_table_build.argtypes = [P, U, U, U, U, U * 65]
    n.vertrix_curve_table_build.restype = U
    n.vertrix_forward_registers.argtypes = [P, U, U, U, U, U]
    n.vertrix_forward_registers.restype = U
    n.vertrix_gate_dispatch_call.argtypes = [P, U, U, U, c.POINTER(U)]
    n.vertrix_gate_dispatch_call.restype = U
    n.vertrix_copy_global16.argtypes = [c.c_void_p, c.c_void_p]
    n.vertrix_return_ebx.argtypes = [U]
    n.vertrix_return_zero.argtypes = []
    n.vertrix_read_global.argtypes = [c.c_void_p]
    n.vertrix_read_global.restype = U
    n.vertrix_copy_dword.argtypes = [c.c_void_p, c.c_void_p]
    original = Original(args.executable)
    cpu = original.cpu
    rng = random.Random(0x45E990)
    returns = []
    outs = []
    pairs = []
    corners = []
    native_log = []

    def handler(address, eax, edx, ebx, ecx, stack):
        if address == 0x440610:
            pair = (rng.getrandbits(32), rng.getrandbits(32))
            corners.append(pair)
            cpu.mem_write(ecx, struct.pack("<I", pair[0]))
            cpu.mem_write(stack[0], struct.pack("<I", pair[1]))
        if address == 0x440990:
            pair = (rng.getrandbits(32), rng.getrandbits(32))
            corners.append(pair)
            cpu.mem_write(eax, struct.pack("<I", pair[0]))
            cpu.mem_write(edx, struct.pack("<I", pair[1]))
        if address == 0x4776A0:
            cpu.mem_write(0x5560B0, rng.randbytes(rng.randrange(0, 8)).replace(b"\0", b"a") + b"\0")
        if address == 0x40EF00:
            pair = (rng.getrandbits(32), rng.getrandbits(32))
            pairs.append(pair)
            cpu.mem_write(eax, struct.pack("<I", pair[0]))
            cpu.mem_write(edx, struct.pack("<I", pair[1]))
        if address == 0x40EF40:
            outs.append(rng.choice([0, 1, 2]))
            cpu.mem_write(eax, struct.pack("<I", outs[-1]))
        if address == 0x4D9060:
            outs.append(rng.getrandbits(32))
            cpu.mem_write(edx + 0x10, struct.pack("<I", outs[-1]))
            cpu.mem_write(edx + 0xC, struct.pack("<I", outs[-1]))
        returns.append(
            0x800100
            if address == 0x4877F0
            else rng.choice([0xFF, 0x1FF, 0x7F, 0x80, rng.getrandbits(32)])
            if address == 0x4177B0
            else rng.choice([0, 1, 1, rng.getrandbits(32)])
        )
        return returns[-1]

    stubs = Stubs(cpu, handler)
    for address, count in CALLEES.items():
        stubs.add(address, count)
    replay = []

    @Call
    def call(site, context):
        s = site.contents
        native_log.append(
            (s.target, s.eax, s.edx, s.ebx, s.ecx)
            + (s.stack, s.stack_next, s.stack_third, s.rest0)[: CALLEES[s.target]]
        )
        if s.target == 0x4D9060:
            s.out_value = outs.pop(0)
        if s.target == 0x440610:
            s.out_ecx, s.out_value = corners.pop(0)
        if s.target == 0x440990:
            s.out_ebx, s.out_ecx = corners.pop(0)
        if s.target == 0x40EF00:
            s.out_ebx, s.out_ecx = pairs.pop(0)
        if s.target == 0x40EF40:
            s.out_value = outs.pop(0)
        return replay.pop(0)

    calls = Calls(call, None)
    totals = {}

    def run(name, address, native, compare=True, **registers):
        stubs.log.clear()
        returns.clear()
        native_log.clear()
        result = original.call(address, **registers) & 0xFFFFFFFF
        replay[:] = list(returns)
        got = native()
        assert not compare or got == result, (name, hex(got), hex(result))
        assert native_log == stubs.log, (name, native_log, stubs.log)
        assert not replay, name
        totals[hex(address)] = totals.get(hex(address), 0) + 1

    for case in range(args.cases):
        eax, edx = rng.getrandbits(32), rng.getrandbits(32)
        a, b, ac, d = (rng.getrandbits(32) for _ in range(4))
        for address, index in ((0x4182F0, 7), (0x418550, 5), (0x418570, 6)):
            run("entry", address, lambda: n.vertrix_resource_entry_call(c.byref(calls), eax, index), eax=eax)
        run("add", 0x416C10, lambda: n.vertrix_point_list_add(c.byref(calls), eax, edx & 0xFFFF), eax=eax, edx=edx)
        run(
            "cond",
            0x4735E0,
            lambda: n.vertrix_point_list_conditional(c.byref(calls), eax & 0xFFFF, edx),
            eax=eax,
            edx=edx,
        )
        run("one", 0x473610, lambda: n.vertrix_point_list_when_one(c.byref(calls), eax, edx % 3), eax=eax, edx=edx % 3)
        run("frame1", 0x45E690, lambda: n.vertrix_resource_one_frame(c.byref(calls), 0x544A34, 0x13))
        run("frame2", 0x45E720, lambda: n.vertrix_resource_one_frame(c.byref(calls), 0x5464E4, 8))
        row, column = rng.randrange(0, 20), rng.randrange(0, 20)
        run(
            "grid",
            0x45E990,
            lambda: n.vertrix_grid_cell_call(c.byref(calls), row, column, a, ac, b, d),
            eax=row,
            edx=column,
            ebx=a,
            ecx=ac,
            args=(b, d),
        )
        run("seven", 0x45F0A0, lambda: n.vertrix_seven_steps(c.byref(calls), eax), eax=eax)
        run("glyph", 0x43F460, lambda: n.vertrix_glyph_present(c.byref(calls), eax, edx), eax=eax, edx=edx)
        run("forward", 0x441120, lambda: n.vertrix_forward_4ea190(c.byref(calls)), eax=0, edx=0)
        before = rng.randbytes(OBJECT_SIZE)
        cpu.mem_write(OBJECT, before)
        buffer = c.create_string_buffer(before, OBJECT_SIZE)
        run(
            "table",
            0x425D30,
            lambda: n.vertrix_object_set_table(c.byref(calls), buffer, OBJECT_SIZE, OBJECT),
            eax=OBJECT,
            edx=0,
        )
        assert buffer.raw == bytes(cpu.mem_read(OBJECT, OBJECT_SIZE)), case
    for case in range(args.cases):
        eax, edx = rng.getrandbits(32), rng.getrandbits(32)
        for address, list_address in (
            (0x471A70, 0x54671C),
            (0x471A80, 0x546744),
            (0x471B00, 0x546730),
            (0x471B80, 0x546758),
            (0x472350, 0x54676C),
        ):
            run("list", address, lambda: n.vertrix_list_clear_call(c.byref(calls), list_address), eax=0, edx=0)
        for address, target, offset in (
            (0x475D90, 0x475800, 4),
            (0x47ED50, 0x4CA370, 0x1C),
            (0x47F8D0, 0x4CA370, 0x3C),
        ):
            run("offset", address, lambda: n.vertrix_offset_call(c.byref(calls), target, eax, offset), eax=eax, edx=0)
        run("slot", 0x476010, lambda: n.vertrix_slot_call(c.byref(calls), eax, edx), eax=eax, edx=edx)
        run("find", 0x476260, lambda: n.vertrix_list_find_call(c.byref(calls), edx), edx=edx)
        flag = rng.choice([0, 1, 2])
        cpu.mem_write(0x5589D4, flag.to_bytes(4, "little"))
        run("flag", 0x478BD0, lambda: n.vertrix_when_flag_call(c.byref(calls), flag, eax), eax=eax, edx=0)
        cpu.mem_write(OBJECT, rng.randbytes(OBJECT_SIZE))
        buffer = c.create_string_buffer(bytes(cpu.mem_read(OBJECT, OBJECT_SIZE)), OBJECT_SIZE)
        run(
            "first",
            0x482740,
            lambda: n.vertrix_forward_first_dword(c.byref(calls), buffer, OBJECT_SIZE),
            eax=OBJECT,
            edx=0,
        )
        table = rng.randbytes(1024)
        cpu.mem_write(0x598D88, table)
        entries = (c.c_uint32 * 256).from_buffer_copy(table)
        run("entry", 0x482A40, lambda: n.vertrix_table_entry_call(c.byref(calls), entries, eax), eax=eax, edx=0)
        run("forward", 0x4872B0, lambda: n.vertrix_forward_call(c.byref(calls), 0x4EA190), eax=0, edx=0)
        run("forward", 0x48D6B0, lambda: n.vertrix_forward_call(c.byref(calls), 0x4D8950), eax=0, edx=0)
        run(
            "forward46b8",
            0x46B800,
            lambda: n.vertrix_forward_registers(c.byref(calls), 0x46B810, eax, 0xFFFFFFFF, 0, 0),
            eax=eax,
            edx=edx,
            ebx=0,
            ecx=0,
        )
        run("entry4", 0x473CD0, lambda: n.vertrix_resource_entry_call(c.byref(calls), eax, 4), eax=eax, edx=0)
        flag, guard = rng.choice([0, 0, 1]), rng.choice([0, 0, rng.getrandbits(32)])
        cpu.mem_write(0x532B40, struct.pack("<I", flag))
        cpu.mem_write(0x558958, struct.pack("<I", guard))
        cpu.mem_write(0x558C7C, struct.pack("<I", a))
        run(
            "guarded",
            0x419490,
            lambda: n.vertrix_guarded_call(c.byref(calls), flag, guard, 0x45FA70, 0, edx, a, ac),
            eax=0,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        run(
            "guarded",
            0x4194B0,
            lambda: n.vertrix_guarded_call(c.byref(calls), flag, guard, 0x45FAB0, a, edx, a, ac),
            eax=a,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        cpu.mem_write(0x800100, struct.pack("<I", a))
        run(
            "pair45",
            0x45ECD0,
            lambda: n.vertrix_resource_pair_call(c.byref(calls), eax, edx, ac, a),
            eax=eax,
            edx=edx,
            ebx=0,
            ecx=ac,
        )
        for current_value in (rng.getrandbits(32), eax):
            cpu.mem_write(0x52F148, struct.pack("<I", current_value))
            current = U(current_value)
            outs.clear()
            run(
                "mode",
                0x40AFC0,
                lambda: n.vertrix_mode_switch_call(c.byref(calls), STACK - 4, c.byref(current), eax, a, ac),
                eax=eax,
                ebx=a,
                ecx=ac,
            )
            assert current.value == int.from_bytes(cpu.mem_read(0x52F148, 4), "little"), case
        for address, name in ((0x4895B0, "attribute"), (0x4895E0, "succeeded"), (0x489610, "size_field")):
            outs.clear()
            run(
                "find",
                address,
                lambda: getattr(
                    n,
                    "vertrix_find_"
                    + {"attribute": "attribute_flag", "succeeded": "succeeded", "size_field": "size_field"}[name],
                )(c.byref(calls), STACK - 4, eax),
                eax=eax,
                ebx=0,
                ecx=0,
            )
        run(
            "scratch",
            0x482610,
            lambda: n.vertrix_scratch_pair_call(c.byref(calls), STACK - 4, eax, edx, a),
            eax=eax,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        gate = rng.choice([0, 1, 1, 2])
        cpu.mem_write(0x5589D4, struct.pack("<I", gate))
        pairs.clear()
        run(
            "pair",
            0x478BF0,
            lambda: n.vertrix_offset_pair_call(c.byref(calls), STACK - 4, gate, eax, edx),
            eax=eax,
            edx=edx,
        )
        pairs.clear()
        run(
            "pair_clamp",
            0x478C40,
            lambda: n.vertrix_offset_pair_clamp_call(c.byref(calls), STACK - 4, gate, eax, edx),
            eax=eax,
            edx=edx,
        )
        gate = rng.choice([0, 0, 1])
        value = rng.getrandbits(32)
        cpu.mem_write(0x532A8C, struct.pack("<I", gate))
        cpu.mem_write(0x532AA4, struct.pack("<I", value))
        cpu.mem_write(0x532AB4, bytes(4))
        stored = U(0)
        run(
            "dispatch",
            0x41D5B0,
            lambda: n.vertrix_gate_dispatch_call(c.byref(calls), eax, gate, value, c.byref(stored)),
            compare=False,
            eax=eax,
        )
        assert stored.value == int.from_bytes(cpu.mem_read(0x532AB4, 4), "little")
        mode = rng.choice([0, 1, 2])
        slot = U(0)
        cpu.mem_write(0x546794, bytes(4))
        run(
            "create",
            0x472D00,
            lambda: n.vertrix_slot_create_call(c.byref(calls), mode, a, ac, c.byref(slot)),
            eax=mode,
            ebx=a,
            ecx=ac,
        )
        assert slot.value == int.from_bytes(cpu.mem_read(0x546794, 4), "little"), case
        for gate in (1, rng.choice([0, 2])):
            cpu.mem_write(0x553648, struct.pack("<I", gate))
            for edx_in in (0, 0x800400):
                cpu.mem_write(0x800400, struct.pack("<I", 0x12345678))
                cleared = U(0x12345678)
                run(
                    "search",
                    0x476530,
                    lambda: n.vertrix_slot_search_call(c.byref(calls), gate, eax, edx_in, a, c.byref(cleared)),
                    eax=eax,
                    edx=edx_in,
                    ebx=a,
                )
                assert cleared.value == int.from_bytes(cpu.mem_read(0x800400, 4), "little"), case
        text = rng.randbytes(rng.randrange(0, 20)).replace(b"\0", b"b") + b"\0"
        cpu.mem_write(0x800500, text + bytes(0x40))
        destination = c.create_string_buffer(text + bytes(0x40), len(text) + 0x40)
        stubs.log.clear()
        returns.clear()
        native_log.clear()
        result = original.call(0x4777C0, eax=0x800500, edx=edx, ecx=ac) & 0xFFFFFFFF
        replay[:] = list(returns)
        appended = bytes(cpu.mem_read(0x5560B0, 16)).split(b"\0")[0] + b"\0"
        got = n.vertrix_text_append_call(c.byref(calls), edx, ac, destination, appended)
        assert got == result and native_log == stubs.log and not replay, ("append", case)
        assert destination.raw == bytes(cpu.mem_read(0x800500, len(destination.raw))), case
        totals["0x4777c0"] = totals.get("0x4777c0", 0) + 1
        table_flags = rng.choice([0, 0x80, 0x80, 0xFF])
        table_count = rng.randrange(-1, 9)
        handles = (U * 8)(*[rng.getrandbits(32) for _ in range(8)])
        cpu.mem_write(0x531B44, struct.pack("<I", table_flags))
        cpu.mem_write(0x531B48, struct.pack("<i", table_count))
        cpu.mem_write(0x531AC4, bytes(handles))
        run(
            "table",
            0x40ED70,
            lambda: n.vertrix_flagged_table_call(c.byref(calls), table_flags, table_count, handles, ac),
            eax=eax,
            ecx=ac,
        )
        pattern = bytes(rng.choice(b"ab") for _ in range(6))
        buffer_p = c.create_string_buffer(pattern, 6)
        length, index, byte = rng.randrange(1, 6), rng.randrange(0, 6), rng.choice(b"ab")
        cpu.mem_write(0x800700, pattern)
        cpu.mem_write(0x8006F8, struct.pack("<I", length))
        cpu.mem_write(0x540010, struct.pack("<I", 0x800700))
        cpu.mem_write(0x540014, struct.pack("<I", index))
        cpu.mem_write(0x800600, struct.pack("<I", 0x800610))
        cpu.mem_write(0x800610, bytes([byte]))
        matcher = Matcher(c.addressof(buffer_p), length, index)
        run(
            "matcher",
            0x417F50,
            lambda: n.vertrix_matcher_feed(c.byref(calls), c.byref(matcher), 0x800600, byte, a, ac),
            eax=0x800600,
            ebx=a,
            ecx=ac,
        )
        assert matcher.index == int.from_bytes(cpu.mem_read(0x540014, 4), "little"), case
        corner_args = [rng.getrandbits(32) for _ in range(3)]
        ca, cb, cc, cd = (rng.getrandbits(32) for _ in range(4))
        cpu.mem_write(0x800800, bytes(16))
        corners.clear()
        stubs.log.clear()
        returns.clear()
        native_log.clear()
        original.call(
            0x4408E0, eax=ca, edx=cb, ebx=cc, ecx=cd, args=(*corner_args, 0x800800, 0x800804, 0x800808, 0x80080C)
        )
        replay[:] = list(returns)
        corners_log = list(stubs.log)
        out = Out()
        n.vertrix_corner_transform_call(c.byref(calls), STACK - 4, ca, cb, cc, cd, (U * 3)(*corner_args), c.byref(out))
        assert native_log == corners_log and not replay, ("corner", case)
        words = (
            int.from_bytes(cpu.mem_read(0x800808, 2), "little"),
            int.from_bytes(cpu.mem_read(0x80080C, 2), "little"),
        )
        dwords = struct.unpack("<II", bytes(cpu.mem_read(0x800800, 8)))
        assert (out.first_dword, out.second_dword) == dwords, ("corner dwords", case)
        assert (out.first_word, out.second_word) == words, ("corner words", case)
        totals["0x4408e0"] = totals.get("0x4408e0", 0) + 1
        scale_a, scale_b = rng.getrandbits(32), rng.getrandbits(32)
        cpu.mem_write(OBJECT + 0xC0, struct.pack("<I", scale_a))
        cpu.mem_write(OBJECT + 0xBC, struct.pack("<I", scale_b))
        run(
            "scale",
            0x4AC560,
            lambda: n.vertrix_object_scale_call(c.byref(calls), OBJECT, scale_a, scale_b, edx, a),
            eax=OBJECT,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        low, high = rng.randrange(-50, 50), rng.randrange(-50, 50)
        if rng.random() < 0.2:
            high = low
        stack_argument = rng.getrandbits(32)
        run(
            "step",
            0x4ACA00,
            lambda: n.vertrix_step_toward_call(
                c.byref(calls), low & 0xFFFFFFFF, high & 0xFFFFFFFF, edx, stack_argument
            ),
            ebx=low & 0xFFFFFFFF,
            ecx=high & 0xFFFFFFFF,
            edx=edx,
            args=(stack_argument,),
        )
        curve_mode, curve_step = rng.choice([1, 1, 2, 5, 0, 6]), rng.choice([0, 3, 70, 0x100, 0x101])
        curve = (U * 65)()
        cpu.mem_write(0x52F1FC, bytes(260))
        run(
            "curve",
            0x40BA00,
            lambda: n.vertrix_curve_table_build(c.byref(calls), curve_mode, curve_step, a, ac, curve),
            eax=curve_mode,
            edx=curve_step,
            ebx=a,
            ecx=ac,
        )
        assert bytes(curve)[:260] == bytes(cpu.mem_read(0x52F1FC, 260)) or curve_mode != 1 or curve_step > 0x100, case
        run(
            "reset",
            0x475A80,
            lambda: n.vertrix_list_reset_calls(c.byref(calls), eax, edx, a, ac),
            eax=eax,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        stack = rng.getrandbits(32)
        run(
            "push",
            0x475AB0,
            lambda: n.vertrix_list_push_call(c.byref(calls), eax, edx, stack),
            eax=eax,
            edx=edx,
            ebx=0,
            ecx=0,
            args=(stack,),
        )
        s2, s3 = rng.getrandbits(32), rng.getrandbits(32)
        run(
            "store",
            0x4764A0,
            lambda: n.vertrix_slot_store_call(c.byref(calls), eax, edx, s2, s3, stack),
            eax=eax,
            edx=edx,
            ebx=s2,
            ecx=s3,
            args=(stack,),
        )
        run("codes", 0x476590, lambda: n.vertrix_two_codes_call(c.byref(calls), eax), eax=eax, edx=0)
        flags = rng.choice([0, 1]), rng.choice([0, 1, 2])
        cpu.mem_write(0x5589D4, struct.pack("<I", flags[0]))
        cpu.mem_write(0x5589DC, struct.pack("<I", flags[1]))
        run(
            "flagged", 0x478B40, lambda: n.vertrix_flagged_call(c.byref(calls), flags[0], flags[1], eax), eax=eax, edx=0
        )
        run("checked", 0x47F9B0, lambda: n.vertrix_checked_calls(c.byref(calls), eax), eax=eax, edx=0, ebx=0)
        run("pair", 0x482BB0, lambda: n.vertrix_flag_pair_call(c.byref(calls), eax), eax=eax, edx=0, ebx=1, ecx=2)
        text = bytes(rng.randrange(1, 256) for _ in range(rng.randrange(0, 30)))
        cpu.mem_write(STRING, text + b"\0")
        run(
            "append",
            0x489760,
            lambda: n.vertrix_string_append_calls(c.byref(calls), eax, text, a),
            eax=eax,
            edx=STRING,
            ebx=a,
            ecx=0,
        )
        cpu.mem_write(0x558CE0, rng.randbytes(16))
        cpu.mem_write(STRING, rng.randbytes(16))
        cpu.reg_write(UC_X86_REG_ESI, STRING)
        stubs.log.clear()
        assert original.call(0x47FBB0, eax=0, edx=0) == STRING
        target = c.create_string_buffer(16)
        n.vertrix_copy_global16(target, bytes(cpu.mem_read(0x558CE0, 16)))
        assert target.raw == bytes(cpu.mem_read(STRING, 16)), case
        totals["0x47fbb0"] = totals.get("0x47fbb0", 0) + 1
        glob = rng.getrandbits(32)
        cpu.mem_write(0x52F90C, struct.pack("<I", glob))
        run("g1", 0x40C1E0, lambda: n.vertrix_global_discard_call(c.byref(calls), glob), eax=0, edx=0)
        run("g2", 0x40C1F0, lambda: n.vertrix_global_pair_call(c.byref(calls), glob, eax, edx), eax=eax, edx=edx)
        run("g3", 0x40C210, lambda: n.vertrix_global_call(c.byref(calls), glob), eax=0, edx=0)
        marker = rng.choice([0xFFFF, rng.getrandbits(32), 0xFFFF])
        cpu.mem_write(0x4F6418, struct.pack("<I", marker))
        run("reset", 0x40AE80, lambda: n.vertrix_module_reset_calls(c.byref(calls), marker), eax=0, edx=0)
        run(
            "forward4b6890",
            0x4B6890,
            lambda: n.vertrix_forward_registers(c.byref(calls), 0x4AE010, eax, edx, a, ac),
            eax=eax,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        run(
            "f40ab",
            0x40AB10,
            lambda: n.vertrix_forward_registers(c.byref(calls), 0x40AB20, 0, edx, 0, 0),
            eax=eax,
            edx=edx,
        )
        for address, target_address in ((0x487A10, 0x487A20), (0x48D620, 0x48D630)):
            run(
                "f487",
                address,
                lambda: n.vertrix_forward_registers(c.byref(calls), target_address, eax, 0, 0, 0),
                eax=eax,
                edx=edx,
            )
        for address, target_address in ((0x4C5BC0, 0x4EA190), (0x4C5BD0, 0x4E7C90), (0x4C5BE0, 0x4EA190)):
            run(
                "edx",
                address,
                lambda: n.vertrix_edx_to_eax_call(c.byref(calls), target_address, edx, 0, 0),
                eax=eax,
                edx=edx,
            )
        assert original.call(0x4C5BF0, ebx=a) == a
        assert original.call(0x4C5C10) == 0
        for address, base in ((0x45E8D0, 0x546458), (0x45EA60, 0x544D7C)):
            flag = rng.choice([0, edx])
            run(
                "indexed",
                address,
                lambda: n.vertrix_indexed_resource_call(c.byref(calls), base, eax, flag, 0),
                eax=eax,
                edx=flag,
                ebx=0,
            )
        run(
            "gridarray",
            0x45E950,
            lambda: n.vertrix_grid_array_call(c.byref(calls), eax, edx, a),
            eax=eax,
            edx=edx,
            ebx=a,
            ecx=0,
        )
        run("slots", 0x4766F0, lambda: n.vertrix_slot_table_reset(c.byref(calls), eax), eax=eax, edx=0)
        run("twostep", 0x4B8170, lambda: n.vertrix_two_step_call(c.byref(calls), eax), eax=eax, edx=0)
        run("member", 0x47F260, lambda: n.vertrix_object_chain_member(c.byref(calls), eax, edx), eax=eax, edx=edx)
        run("sweep", 0x4760F0, lambda: n.vertrix_index_sweep_call(c.byref(calls), 0x476140, eax), eax=eax, edx=0, ebx=0)
        run(
            "sweep2", 0x4760C0, lambda: n.vertrix_index_sweep_call(c.byref(calls), 0x476120, eax), eax=eax, edx=0, ebx=0
        )
        run("codes2", 0x4765B0, lambda: n.vertrix_fixed_codes_call(c.byref(calls), eax), eax=eax, edx=0, ebx=0)
        current = U(rng.choice([edx, rng.getrandbits(32)]))
        cpu.mem_write(0x553648, struct.pack("<I", current.value))
        run(
            "switch",
            0x4766B0,
            lambda: n.vertrix_slot_table_switch(c.byref(calls), eax, edx, c.byref(current)),
            eax=eax,
            edx=edx,
            ebx=0,
        )
        assert current.value == int.from_bytes(cpu.mem_read(0x553648, 4), "little"), case
        run(
            "neighbour",
            0x479DF0,
            lambda: n.vertrix_neighbour_calls(c.byref(calls), eax, edx, a, ac),
            eax=eax,
            edx=edx,
            ebx=a,
            ecx=ac,
        )
        items = (U * 76)(*[rng.getrandbits(32) for _ in range(76)])
        cpu.mem_write(0x533164, bytes(items))
        stubs.log.clear()
        returns.clear()
        native_log.clear()
        result = original.call(0x415E10, eax=0, edx=0, ebx=a, ecx=0) & 0xFFFFFFFF
        replay[:] = list(returns)
        got = n.vertrix_clear_each_call(c.byref(calls), c.byref(items), a)
        assert got == result and native_log == stubs.log and not replay, ("clear", case)
        assert bytes(items) == bytes(cpu.mem_read(0x533164, 304)), case
        totals["0x415e10"] = totals.get("0x415e10", 0) + 1
        source, value = 0x5BB518, rng.getrandbits(32)
        cpu.mem_write(source, value.to_bytes(4, "little"))
        destination = c.c_uint32(rng.getrandbits(32))
        original.call(0x48C370)
        n.vertrix_copy_dword(c.byref(destination), c.byref(c.c_uint32(value)))
        assert destination.value == int.from_bytes(cpu.mem_read(0x5BD834, 4), "little"), case
        totals["0x48c370"] = totals.get("0x48c370", 0) + 1
        cpu.mem_write(0x5BD83C, struct.pack("<I", value))
        assert n.vertrix_read_global(c.byref(c.c_uint32(value))) == original.call(0x4B7DA0), case
        totals["0x4b7da0"] = totals.get("0x4b7da0", 0) + 1
    assert totals.get("0x4b6890") == args.cases, (totals.get("0x4b6890"), args.cases)
    reset_rng = random.Random(0x417F40)
    reset_writes = []

    def track_reset_write(cpu, access, address, width, value, context):
        reset_writes.append((address, width, value))

    reset_hook = cpu.hook_add(UC_HOOK_MEM_WRITE, track_reset_write, begin=0x400000, end=0x5FFFFF)
    reset_count = 0
    for case in range(args.reset_cases):
        memory = bytearray(reset_rng.randbytes(32))
        pattern = reset_rng.getrandbits(32)
        index = reset_rng.getrandbits(32)
        struct.pack_into("<II", memory, 8, pattern, index)
        cpu.mem_write(0x540008, bytes(memory))
        length = reset_rng.getrandbits(32)
        matcher = Matcher(pattern, length, index)
        eax = (0, 1, 0x80000000, 0xFFFFFFFF)[case] if case < 4 else reset_rng.getrandbits(32)
        edx, ebx, ecx = (reset_rng.getrandbits(32) for _ in range(3))
        reset_writes.clear()
        stubs.log.clear()
        expected = original.call(0x417F40, eax=eax, edx=edx, ebx=ebx, ecx=ecx)
        got = n.vertrix_matcher_reset_full(c.byref(matcher), eax)
        struct.pack_into("<II", memory, 8, matcher.pattern or 0, matcher.index)
        assert expected == got == eax, (case, hex(expected), hex(got), hex(eax))
        assert matcher.length == length and (matcher.pattern or 0) == pattern, case
        assert memory == bytes(cpu.mem_read(0x540008, 32)), case
        assert reset_writes == [(0x540014, 4, 0)], (case, reset_writes)
        assert not stubs.log, (case, stubs.log)
        assert [cpu.reg_read(reg) for reg in (UC_X86_REG_EDX, UC_X86_REG_EBX, UC_X86_REG_ECX)] == [edx, ebx, ecx], case
        reset_count += 1
    cpu.hook_del(reset_hook)
    assert reset_count == args.reset_cases
    totals["0x417f40"] = reset_count
    assert n.vertrix_matcher_reset_full(None, 0xDEADBEEF) == 0

    dispatch_report = verify_gate_dispatch_full(n, args)
    totals["0x41d5b0"] += dispatch_report["complete_original_executions"]
    report = {
        "status": "passed",
        "gate_dispatch_full": dispatch_report,
        "complete_original_executions": totals,
        "total_verified_executions": sum(totals.values()),
        "matcher_reset_full_return_memory_register_cases": reset_count,
        "matcher_reset_native_null_rejections": 1,
        "scope": "Each wrapper executes completely in the original with its callees stubbed "
        "and logged; callee calls and recovered storage effects compare. Return-preserving "
        "helpers compare EAX; legacy void and exception helpers compare documented "
        "recovered effects. Full gate dispatch separately verifies every normal return, "
        "live memory access and callback register under mutations. Matcher reset 417f40 additionally compares incoming EAX "
        "preservation, exact original global write 540014=0, surrounding 32-byte memory, "
        "unchanged pattern/length and original EDX/EBX/ECX preservation.",
    }
    (args.build_dir / "call-glue-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
