#!/usr/bin/env python3
"""Run a -DV3_PROF Wii build headless in Dolphin and print its frame profile.

    tools/wii_bench.py --dolphin dolphin-emu-nogui --dol build/.../vertrix2.dol \
        --folder vertrix2 --data Vertrix2.vf --work DIR [--seconds N]

The DOL reads its files from sd:/apps/FOLDER/, so DIR/sd is synchronised as the SD card. The
build should script its own input (V3_WII_SCRIPT) and end with a `quit` step; --seconds only
bounds a run that never quits. Times are the emulated console's, not the host's. Dolphin does
not model cache misses, so compare builds with each other, not with a real Wii.
"""

import argparse
import mmap
import pathlib
import re
import shutil
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dolphin", required=True, help="path to dolphin-emu-nogui or to Dolphin")
    parser.add_argument("--dol", required=True)
    parser.add_argument("--folder", required=True, help="apps/FOLDER on the SD card")
    parser.add_argument("--data", nargs="+", required=True, help="the game's own files and folders")
    parser.add_argument("--work", required=True, help="scratch directory, replaced")
    parser.add_argument("--seconds", type=int, default=900, help="host-time limit")
    parser.add_argument("--script", help="a Dolphin Python script (a scripting build of Dolphin)")
    args = parser.parse_args()

    work = pathlib.Path(args.work).resolve()
    shutil.rmtree(work, ignore_errors=True)
    app = work / "sd" / "apps" / args.folder
    app.mkdir(parents=True)
    for name in map(pathlib.Path, args.data):
        if name.is_dir():
            shutil.copytree(name, app / name.name)
        else:
            shutil.copy(name, app)
    (work / "user").mkdir()

    settings = {
        "Dolphin.Core.WiiSDCard": "True",
        "Dolphin.Core.WiiSDCardAllowWrites": "True",
        "Dolphin.Core.WiiSDCardEnableFolderSync": "True",
        "Dolphin.General.WiiSDCardSyncFolder": str(work / "sd"),
        "Dolphin.Core.EmulationSpeed": "0",
        "Dolphin.Interface.UsePanicHandlers": "False",
        "Dolphin.Analytics.PermissionAsked": "True",
        "Dolphin.Analytics.Enabled": "False",
    }
    # dolphin-emu-nogui runs without a window; the Qt program only in batch mode.
    headless = ["-p", "headless"] if "nogui" in pathlib.Path(args.dolphin).name else ["-b"]
    command = [args.dolphin, *headless, "-v", "Null", "-u", str(work / "user")]
    for key, value in settings.items():
        command += ["-C", f"{key}={value}"]
    if args.script:
        command += [f"--script={pathlib.Path(args.script).resolve()}"]
    command += ["-e", str(pathlib.Path(args.dol).resolve())]

    log = app / f"{args.folder}.log"
    with open(work / "dolphin.log", "wb") as out:
        process = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT)
        try:
            process.wait(timeout=args.seconds)
        except subprocess.TimeoutExpired:
            # An orderly stop, so that Dolphin writes the card back to the folder.
            process.terminate()
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    # Dolphin writes the card back to the folder only when it stops by itself. Otherwise the
    # lines are in the card image: the game syncs its log after each one.
    if not log.exists():
        image = work / "user" / "Load" / "WiiSD.raw"
        if not image.exists():
            raise SystemExit(f"no log at {log}; see {work / 'dolphin.log'}")
        with open(image, "rb") as card, mmap.mmap(card.fileno(), 0, access=mmap.ACCESS_READ) as m:
            lines = dict.fromkeys(re.findall(rb"\[ *\d+\.\d{3}\] [ -~]*\n", m))
        log.write_bytes(b"".join(lines))
    for line in log.read_text(errors="replace").splitlines():
        if re.search(r"prof:|FATAL|TRAP|game exited|quit|frame \d", line):
            print(line)


if __name__ == "__main__":
    main()
