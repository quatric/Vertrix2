"""Compare shared volume-column and main pitch-effect state with original dispatch."""

import argparse, ctypes, json, random, struct, subprocess
from pathlib import Path
from original import Original, BOARD, MASK, BLOCKS
from verify_mixer_row import State as Row, View
from verify_mixer_volume_column import State as Column, NAMES, OFFSETS
from verify_sequence_advance import row_state, reconstruct, INSTRUMENT_BASE, SAMPLE_BASE, Pattern, Reader
from verify_mixer_timed_trigger import Instrument
from verify_mixer_sample_selection import Pitch
from verify_mixer_sequence_row import State as Sequence, NAMES as SN, OFFSETS as SO
from verify_mixer_global_effects import State as Global
from verify_mixer_playback_tick import State as Playback, Instrument as PlaybackInstrument, Envelope
from verify_mixer_envelope import Point, State as EnvelopeState
from verify_mixer_instrument_vibrato import State as Vibrato
from verify_mixer_publish import Command
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_EBX, UC_X86_REG_ESP, UC_X86_REG_EIP


class Song(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint16),
        ("restart", ctypes.c_uint16),
        ("orders", ctypes.POINTER(ctypes.c_uint8)),
        ("order_storage", ctypes.c_size_t),
        ("patterns", ctypes.POINTER(Pattern)),
        ("pattern_count", ctypes.c_uint16),
        ("instrument_count", ctypes.c_uint16),
        ("instruments", ctypes.c_void_p),
        ("row_instruments", ctypes.POINTER(View)),
        ("linear", ctypes.c_int),
        ("module_flags", ctypes.c_uint8),
    ]


class RuntimeInstrument(ctypes.Structure):
    _fields_ = [("trigger", Instrument), ("playback", PlaybackInstrument), ("first_sample", ctypes.c_uint32)]


class Publication(ctypes.Structure):
    _fields_ = [("commands", Command * 7), ("count", ctypes.c_size_t)]


class Memory(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in ("down", "up", "tremolo_depth", "tremolo_speed", "sample_offset")] + [
        (n, ctypes.c_uint8)
        for n in (
            "volume",
            "pan",
            "tremor",
            "extra_decrease",
            "extra_increase",
            "retrigger_transform",
            "retrigger_interval",
        )
    ]


class Extended(ctypes.Structure):
    _fields_ = [
        ("start", ctypes.c_uint32),
        ("remaining", ctypes.c_uint32),
        ("decrease", ctypes.c_uint8),
        ("increase", ctypes.c_uint8),
        ("glissando", ctypes.c_uint8),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--build-dir", type=Path, required=True)
    args = parser.parse_args()
    build = args.build_dir.resolve()
    build.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "source"
    library = build / "sequence-tick.dylib"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            *[str(source / n) for n in ("sequencer.c", "mixer.c", "xm.c", "vf.c", "audio.c")],
            "-o",
            str(library),
        ],
        check=True,
    )
    native = ctypes.CDLL(str(library))
    native.vertrix_sequence_volume.argtypes = [ctypes.c_int32, ctypes.POINTER(Row), ctypes.POINTER(Column)]
    Callback = ctypes.CFUNCTYPE(None, ctypes.c_uint8, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    native.vertrix_sequence_effect.argtypes = [
        ctypes.c_int32,
        ctypes.c_int,
        ctypes.c_uint16,
        ctypes.POINTER(Instrument),
        ctypes.POINTER(Row),
        ctypes.POINTER(Column),
        ctypes.POINTER(Memory),
        ctypes.POINTER(Extended),
        ctypes.POINTER(Sequence),
        ctypes.POINTER(Global),
        ctypes.POINTER(ctypes.c_uint32),
        Callback,
        ctypes.c_void_p,
    ]
    native.vertrix_sequence_playback.argtypes = [
        ctypes.POINTER(PlaybackInstrument),
        ctypes.POINTER(Row),
        ctypes.POINTER(Playback),
    ]
    native.vertrix_sequence_publish.argtypes = [
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(Row),
        ctypes.POINTER(Playback),
        ctypes.POINTER(Command),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    native.vertrix_sequence_tick.argtypes = [
        ctypes.POINTER(Song),
        ctypes.POINTER(Sequence),
        ctypes.POINTER(Global),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(Reader),
        ctypes.POINTER(Row),
        ctypes.POINTER(Column),
        ctypes.POINTER(Memory),
        ctypes.POINTER(Extended),
        ctypes.POINTER(Playback),
        ctypes.c_size_t,
        ctypes.POINTER(Publication),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_int),
        Callback,
        ctypes.c_void_p,
    ]
    original = Original(args.executable)
    rng = random.Random(0x40DC51)
    sequences = 4000
    ticks = 6
    effects = tuple(range(256))
    events = []
    native_events = []
    callback_address = 0x700100

    def capture(cpu, address, size, context):
        events.append((cpu.reg_read(UC_X86_REG_EAX), cpu.reg_read(UC_X86_REG_EDX), cpu.reg_read(UC_X86_REG_EBX)))
        stack = cpu.reg_read(UC_X86_REG_ESP)
        target = struct.unpack("<I", cpu.mem_read(stack, 4))[0]
        cpu.reg_write(UC_X86_REG_ESP, stack + 4)
        cpu.reg_write(UC_X86_REG_EIP, target)

    hook = original.cpu.hook_add(UC_HOOK_CODE, capture, begin=callback_address, end=callback_address)

    def native_capture(parameter, order, row, context):
        assert context == 123
        native_events.append((parameter, order, row))

    callback = Callback(native_capture)
    absent_callback = Callback()
    mixer_events = []
    commands_checked = 0
    addresses = (0x40ADB0, 0x40ADE0, 0x40ADD0, 0x40ADF0, 0x40AE00, 0x40AE10, 0x40ADC0)

    def capture_mixer(cpu, address, size, context):
        kind = addresses.index(address)
        value = cpu.reg_read(UC_X86_REG_EDX)
        slot = cpu.reg_read(UC_X86_REG_EAX) - 1
        assert 0 <= slot < channels
        if kind == 0:
            value = (value - 36 - SAMPLE_BASE) // 60 + 1
        if kind in (2, 6):
            value = 0
        mixer_events.append((slot, kind, value))
        stack = cpu.reg_read(UC_X86_REG_ESP)
        target = struct.unpack("<I", cpu.mem_read(stack, 4))[0]
        cpu.reg_write(UC_X86_REG_ESP, stack + 4)
        cpu.reg_write(UC_X86_REG_EIP, target)

    mixer_hooks = [original.cpu.hook_add(UC_HOOK_CODE, capture_mixer, begin=a, end=a) for a in addresses]
    tempo_events = []

    def capture_tempo(cpu, address, size, context):
        tempo_events.append(cpu.reg_read(UC_X86_REG_EAX))
        stack = cpu.reg_read(UC_X86_REG_ESP)
        target = struct.unpack("<I", cpu.mem_read(stack, 4))[0]
        cpu.reg_write(UC_X86_REG_ESP, stack + 4)
        cpu.reg_write(UC_X86_REG_EIP, target)

    tempo_hook = original.cpu.hook_add(UC_HOOK_CODE, capture_tempo, begin=0x40AC20, end=0x40AC20)
    callback_calls = 0
    processed_channels = 0
    stopped_ticks = 0
    row_advances = 0
    for index in range(sequences):
        data = bytearray(rng.randbytes(180))
        present = index % 3 != 0
        struct.pack_into("<II", data, 52, INSTRUMENT_BASE if present else 0, SAMPLE_BASE + 240 + rng.randrange(4) * 60)
        data[110] %= 16
        data[7] = rng.randrange(256)
        descriptor = bytearray(rng.randbytes(252))
        sample_bytes = rng.randbytes(240)
        mapping = (ctypes.c_uint8 * 96)(*[rng.randrange(7) for _ in range(96)])
        pitches = (Pitch * 4)(*[Pitch(*struct.unpack_from("<bb", sample_bytes, i * 60 + 34)) for i in range(4)])
        descriptor[32:128] = bytes(mapping)
        struct.pack_into("<H", descriptor, 128, 4)
        struct.pack_into("<I", descriptor, 248, SAMPLE_BASE)
        points = []
        envelopes = []
        for po, mo, so in ((136, 184, 128), (192, 240, 144)):
            array = (Point * 12)(*[Point(rng.randrange(65536), rng.randrange(65536)) for _ in range(12)])
            points.append(array)
            descriptor[po : po + 48] = bytes(array)
            count, flags, sustain, start, end = (
                rng.randrange(13),
                rng.randrange(256),
                rng.randrange(12),
                rng.randrange(12),
                rng.randrange(12),
            )
            descriptor[mo : mo + 5] = bytes((count, sustain, start, end, flags))
            envelopes.append(Envelope(array, 12, count, flags, sustain, start, end))
            struct.pack_into("<I", data, so + 8, rng.randrange(12))
        playback_instrument = PlaybackInstrument(*envelopes, descriptor[130], descriptor[132], descriptor[133])
        instrument = Instrument(
            mapping,
            pitches,
            4,
            struct.unpack_from("<H", descriptor, 134)[0],
            descriptor[188],
            descriptor[244],
            descriptor[131],
            descriptor[132],
        )
        original.cpu.mem_write(INSTRUMENT_BASE, bytes(descriptor))
        original.cpu.mem_write(SAMPLE_BASE, sample_bytes)
        data[3] = effects[index % len(effects)]
        linear = index % 2
        if index % 3 == 0:
            struct.pack_into("<II", data, 16, rng.randrange(65), rng.randrange(65))
            struct.pack_into("<II", data, 36, rng.randrange(1, 0x7D00), rng.randrange(1, 0x7D00))
            struct.pack_into("<ii", data, 8, rng.randrange(-128, 128), rng.randrange(-12, 13))
            data[7] = rng.randrange(1, 97)
        row = row_state(data)
        column = Column(*[struct.unpack_from("<I", data, o)[0] for o in OFFSETS], data[60], data[1])
        playback = Playback(
            *struct.unpack_from("<4I", data, 20),
            *struct.unpack_from("<II", data, 120),
            EnvelopeState(*struct.unpack_from("<4I", data, 128)),
            EnvelopeState(*struct.unpack_from("<4I", data, 144)),
            Vibrato(*struct.unpack_from("<III", data, 160), *struct.unpack_from("<II", data, 40), data[0], data[1]),
        )
        memory = Memory(
            *[struct.unpack_from("<I", data, o)[0] for o in (88, 92, 80, 84, 116)],
            *[data[o] for o in (104, 105, 113, 108, 109, 110, 111)],
        )
        extended = Extended(*struct.unpack_from("<II", data, 172), data[106], data[107], data[61])
        region = bytearray(rng.randbytes(64))
        region[0] = index % 256
        for offset, value in (
            (8, (0xFFFFFFFF, 0, 1)[index % 3]),
            (12, rng.randrange(10)),
            (16, 6),
            (20, 0),
            (24, rng.randrange(6)),
            (28, rng.randrange(1, 9)),
            (44, rng.randrange(6)),
            (48, rng.randrange(6)),
            (52, index % 3),
        ):
            struct.pack_into("<I", region, offset, value)
        sequence = Sequence(*[struct.unpack_from("<I", region, o)[0] for o in SO], region[0])
        delay = ctypes.c_uint32(struct.unpack_from("<I", region, 52)[0])
        global_state = Global(*struct.unpack_from("<4I", region, 28), region[0])
        song_length = rng.randrange(65536)
        song = bytearray(344)
        struct.pack_into("<H", song, 34, song_length)
        original.cpu.mem_write(MASK, bytes(song))
        original.cpu.mem_write(0x53043C, struct.pack("<I", MASK))
        callback_present = index % 2 == 0
        struct.pack_into("<I", region, 56, callback_address if callback_present else 0)
        channels = index % 4
        volumes = (ctypes.c_uint8 * 4)(*[sample_bytes[i * 60 + 32] for i in range(4)])
        pans = (ctypes.c_uint8 * 4)(*[sample_bytes[i * 60 + 33] for i in range(4)])
        row_views = (View * 2)(View(instrument, volumes, pans), View(instrument, volumes, pans))
        second_descriptor = bytearray(descriptor)
        struct.pack_into("<I", second_descriptor, 248, SAMPLE_BASE + 240)
        original.cpu.mem_write(INSTRUMENT_BASE + 252, bytes(second_descriptor))
        original.cpu.mem_write(SAMPLE_BASE + 240, sample_bytes)
        song_length = 4
        restart = index % 6
        orders = (ctypes.c_uint8 * 4)(0, 1, 2, 1)
        patterns = (Pattern * 2)()
        buffers = []
        metadata = bytearray(24)
        for pi in range(2):
            packed = bytearray()
            for cell in range(64 * max(channels, 1)):
                fields = bytes(
                    (rng.randrange(110), rng.randrange(4), rng.randrange(256), rng.randrange(36), rng.randrange(256))
                )
                packed.append(0x9F)
                packed.extend(fields)
            buffer = (ctypes.c_uint8 * len(packed)).from_buffer_copy(packed)
            buffers.append(buffer)
            original.cpu.mem_write(BLOCKS + pi * 4096, bytes(packed))
            patterns[pi] = Pattern(channels, 6, len(packed), ctypes.addressof(buffer))
            struct.pack_into("<H", metadata, pi * 12 + 4, 6)
            struct.pack_into("<I", metadata, pi * 12 + 8, BLOCKS + pi * 4096)
        original.cpu.mem_write(MASK + 512, bytes(metadata))
        song_bytes = bytearray(344)
        struct.pack_into("<HH", song_bytes, 34, song_length, restart)
        struct.pack_into("<HH", song_bytes, 40, 2, 2)
        song_bytes[48:52] = bytes(orders)
        struct.pack_into("<II", song_bytes, 336, MASK + 512, INSTRUMENT_BASE)
        original.cpu.mem_write(MASK, bytes(song_bytes))
        original.cpu.mem_write(0x530440, struct.pack("<I", BLOCKS))
        reader = Reader(ctypes.addressof(buffers[0]), len(buffers[0]), 0)
        module_flags = rng.randrange(256)
        region[3] = module_flags
        runtime = (RuntimeInstrument * 2)(
            RuntimeInstrument(instrument, playback_instrument, 0), RuntimeInstrument(instrument, playback_instrument, 4)
        )
        native_song = Song(
            song_length, restart, orders, 4, patterns, 2, 2, ctypes.addressof(runtime), row_views, linear, module_flags
        )
        rows = (Row * channels)(*[row for _ in range(channels)])
        columns = (Column * channels)(*[column for _ in range(channels)])
        memories = (Memory * channels)(*[memory for _ in range(channels)])
        extensions = (Extended * channels)(*[extended for _ in range(channels)])
        playbacks = (Playback * channels)(*[playback for _ in range(channels)])
        publications = (Publication * channels)()
        records = [bytearray(data) for _ in range(channels)]
        for ci in range(channels):
            original.cpu.mem_write(0x531AC4 + ci * 4, struct.pack("<I", ci + 1))
        struct.pack_into("<I", region, 4, channels)
        output = ctypes.c_uint32(rng.getrandbits(32))
        changed = ctypes.c_int(-1)
        for ti in range(ticks):
            tick = sequence.tick
            region[2] = linear
            for ci in range(channels):
                if not tick:
                    records[ci][3] = index % 256 if not ti and ci == 0 else rng.randrange(256)
                    records[ci][2] = rng.randrange(256)
                    records[ci][4] = rng.randrange(256)
                    rows[ci].selection.effect = records[ci][3]
                    rows[ci].selection.volume = records[ci][2]
                    rows[ci].parameter = records[ci][4]
            original.cpu.mem_write(0x531B44, bytes(region))
            if channels:
                original.cpu.mem_write(0x530444, b"".join(records))
            events.clear()
            native_events.clear()
            mixer_events.clear()
            tempo_events.clear()
            prior_output = output.value
            prior_stopped = bool(sequence.flags & 0x20)
            prior_native = tuple(
                bytes(state)
                for state in (
                    sequence,
                    global_state,
                    reader,
                    rows,
                    columns,
                    memories,
                    extensions,
                    playbacks,
                    publications,
                )
            ) + (delay.value, output.value, changed.value)
            original.call(0x40EB10)
            if (
                not prior_stopped
                and ctypes.c_int32((sequence.tick + 1) & 0xFFFFFFFF).value >= ctypes.c_int32(global_state.speed).value
            ):
                row_advances += 1
            result = native.vertrix_sequence_tick(
                ctypes.byref(native_song),
                ctypes.byref(sequence),
                ctypes.byref(global_state),
                ctypes.byref(delay),
                ctypes.byref(reader),
                rows,
                columns,
                memories,
                extensions,
                playbacks,
                channels,
                publications,
                ctypes.byref(output),
                ctypes.byref(changed),
                callback if callback_present else absent_callback,
                123,
            )
            assert result == (0 if prior_stopped else 1), (index, ti, result)
            if prior_stopped:
                stopped_ticks += 1
                assert (
                    tuple(
                        bytes(state)
                        for state in (
                            sequence,
                            global_state,
                            reader,
                            rows,
                            columns,
                            memories,
                            extensions,
                            playbacks,
                            publications,
                        )
                    )
                    + (delay.value, output.value, changed.value)
                    == prior_native
                )
                if channels:
                    assert b"".join(records) == bytes(original.cpu.mem_read(0x530444, channels * 180))
                assert not events and not mixer_events and not tempo_events
                assert bytes(region) == bytes(original.cpu.mem_read(0x531B44, 64))
                continue
            assert events == native_events, (index, ti, "callbacks")
            callback_calls += len(events)
            assert changed.value == bool(tempo_events) and output.value == (
                tempo_events[0] if tempo_events else prior_output
            )
            emitted = [
                (ci, publications[ci].commands[j].kind, publications[ci].commands[j].value)
                for ci in range(channels)
                for j in range(publications[ci].count)
            ]
            assert emitted == mixer_events, (index, ti, "publication")
            commands_checked += len(emitted)
            global_actual = bytearray(region)
            global_actual[0] = sequence.flags
            for name, offset in zip(SN, SO):
                struct.pack_into("<I", global_actual, offset, getattr(sequence, name))
            struct.pack_into(
                "<4I",
                global_actual,
                28,
                global_state.speed,
                global_state.tempo,
                global_state.volume,
                global_state.memory,
            )
            struct.pack_into("<I", global_actual, 52, delay.value)
            assert bytes(global_actual[:60]) == bytes(original.cpu.mem_read(0x531B44, 60)), (index, ti, "globals")
            region = global_actual
            packed_pointer = struct.unpack("<I", original.cpu.mem_read(0x530440, 4))[0]
            expected_pointer = (
                0
                if not reader.data
                else BLOCKS + (0 if reader.data == ctypes.addressof(buffers[0]) else 4096) + reader.cursor
            )
            assert expected_pointer == packed_pointer, (index, ti, "reader")
            for ci in range(channels):
                actual = bytearray(reconstruct(records[ci], rows[ci]))
                column = columns[ci]
                memory = memories[ci]
                extended = extensions[ci]
                playback = playbacks[ci]
                for name, offset in zip(NAMES, OFFSETS):
                    struct.pack_into("<I", actual, offset, getattr(column, name))
                for name, offset in zip(
                    ("down", "up", "tremolo_depth", "tremolo_speed", "sample_offset"), (88, 92, 80, 84, 116)
                ):
                    struct.pack_into("<I", actual, offset, getattr(memory, name))
                for name, offset in zip(
                    (
                        "volume",
                        "pan",
                        "tremor",
                        "extra_decrease",
                        "extra_increase",
                        "retrigger_transform",
                        "retrigger_interval",
                    ),
                    (104, 105, 113, 108, 109, 110, 111),
                ):
                    actual[offset] = getattr(memory, name)
                struct.pack_into("<II", actual, 172, extended.start, extended.remaining)
                actual[106] = extended.decrease
                actual[107] = extended.increase
                actual[61] = extended.glissando
                struct.pack_into("<I", actual, 24, playback.output_volume)
                struct.pack_into("<I", actual, 32, playback.output_pan)
                struct.pack_into("<I", actual, 44, playback.vibrato.output)
                for offset, env in ((128, playback.volume), (144, playback.pan)):
                    struct.pack_into("<4I", actual, offset, env.tick, env.value, env.point, env.slope)
                assert bytes(actual) == bytes(original.cpu.mem_read(0x530444 + ci * 180, 180)), (
                    index,
                    ti,
                    ci,
                    "channel",
                )
                assert rows[ci].selection.flags == rows[ci].defaults.flags == playback.vibrato.flags == 0
                records[ci] = actual
                processed_channels += 1
    before = bytes(sequence), bytes(global_state), delay.value, output.value, changed.value
    assert (
        native.vertrix_sequence_tick(
            None,
            ctypes.byref(sequence),
            ctypes.byref(global_state),
            ctypes.byref(delay),
            ctypes.byref(reader),
            rows,
            columns,
            memories,
            extensions,
            playbacks,
            channels,
            publications,
            ctypes.byref(output),
            ctypes.byref(changed),
            absent_callback,
            None,
        )
        == -1
    )
    assert (bytes(sequence), bytes(global_state), delay.value, output.value, changed.value) == before
    original.cpu.hook_del(hook)
    for handle in mixer_hooks:
        original.cpu.hook_del(handle)
    original.cpu.hook_del(tempo_hook)
    assert callback_calls
    report = {
        "status": "passed",
        "sequences": sequences,
        "integrated_ticks": sequences * ticks,
        "processed_channels": processed_channels,
        "stopped_ticks": stopped_ticks,
        "row_advance_requests": row_advances,
        "callback_calls": callback_calls,
        "mixer_commands_checked": commands_checked,
        "scope": "Complete original 0x40eb10 tick, including real row advancement/packed decode, zero to three channels and six consecutive ticks. Whole 180-byte channels, 60-byte globals and packed pointers; all effects, envelopes, pending updates and final command order. Application callback, tempo setter and mixer wrappers captured; row/effect/envelope routines execute normally. Excludes command/audio execution and real VF music runtime views.",
    }
    (build / "sequence-tick-verification.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
