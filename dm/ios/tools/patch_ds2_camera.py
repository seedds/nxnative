#!/usr/bin/env python3
"""Install the build-bound Darksiders II camera observation gate into extracted IPA modules."""
import argparse
import hashlib
import json
import re
import struct
from pathlib import Path

BUILD_ID = "173e2edea9e5d9408b125f2cb3436422"
MAIN_SHA256 = "856005628a91fb68c12628efab53c0972600db1c47b8bdd2d11c89e73e010118"
SITE = 0x108EE04
ORIGINAL_WORD = 0xF9401800
ORIGINAL = struct.pack("<I", ORIGINAL_WORD)
OBS_ID = 31


def adrp(rd, pc, target):
    imm = ((target & ~0xFFF) - (pc & ~0xFFF)) >> 12
    if not -(1 << 20) <= imm < (1 << 20):
        raise ValueError("ADRP target out of range")
    return 0x90000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7FFFF) << 5) | rd


def ldrx(rt, rn, imm12=0):
    if not 0 <= imm12 < 4096:
        raise ValueError("LDR immediate out of range")
    return 0xF9400000 | (imm12 << 10) | (rn << 5) | rt


def addx(rd, rn, rm):
    return 0x8B000000 | (rm << 16) | (rn << 5) | rd


def branch(frm, to):
    delta = to - frm
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise ValueError(f"B target out of range: {frm:#x} -> {to:#x}")
    return 0x14000000 | ((delta >> 2) & 0x03FFFFFF)


def parse_header(path):
    out = {}
    for line in path.read_text().splitlines():
        match = re.match(r"^# ([A-Z0-9_]+)\s+([^\s]+)", line)
        if match:
            out[match.group(1)] = match.group(2)
    return out


def patch(extracted):
    root = Path(extracted)
    patched = root / "patched"
    dm = root / "dm"
    binary = patched / "main.patched.bin"
    fixups = patched / "main.fixups.tsv"
    gates = dm / "main.gates.tsv"
    obs = dm / "main.obs.tsv"
    for path in (binary, fixups, gates, obs):
        if not path.is_file():
            raise SystemExit(f"missing extracted input: {path}")

    header = parse_header(fixups)
    if header.get("BUILD_ID") != BUILD_ID:
        raise SystemExit("main build ID mismatch")
    if int(header.get("KEY_PAGE_OFF", "0"), 0) != 0x3874000:
        raise SystemExit("unexpected key page offset")
    if int(header.get("KEY_KGATE_IDX", "-1"), 0) != 3:
        raise SystemExit("unexpected KGATE key index")

    data = bytearray(binary.read_bytes())
    digest = hashlib.sha256(data).hexdigest()
    if digest != MAIN_SHA256:
        raise SystemExit(f"main image hash mismatch: {digest}")
    if data[SITE:SITE + 4] != ORIGINAL:
        raise SystemExit(f"camera observation site mismatch: {data[SITE:SITE + 4].hex()}")
    if any(line.startswith(f"{SITE:#x}\t") for line in obs.read_text().splitlines()):
        raise SystemExit("camera observation already exists")

    # Use only the zero-filled tail of the original x1 patch section.
    patch_off = int(header["PATCH_OFF"], 0)
    tail = len(data)
    while tail > patch_off and data[tail - 1] == 0:
        tail -= 1
    start = (tail + 3) & ~3
    gate_rows = [
        line.split("\t")
        for line in gates.read_text().splitlines()
        if line and not line.startswith("#")
    ]
    last_ret = max((int(row[0], 0) for row in gate_rows), default=patch_off)
    if last_ret + 12 > start:
        raise SystemExit(
            f"existing gate code may overlap patch tail: {last_ret + 12:#x} > {start:#x}"
        )
    if start + 44 > len(data):
        raise SystemExit("not enough unused patch-section space")
    if any(data[start:start + 44]):
        raise SystemExit("patch-section tail is not empty")

    # site_obs() equivalent: preserve x29/x30, enter the host gate, restore registers,
    # replay the original instruction, then return to the next guest instruction.
    words = [
        0xA9800000 | ((-2 & 0x7F) << 15) | (30 << 10) | (31 << 5) | 29,
        0xD53BD060 | 30,
        adrp(29, start + 8, int(header["KEY_PAGE_OFF"], 0)),
        ldrx(29, 29, 3),
        addx(30, 30, 29),
        ldrx(30, 30),
        ldrx(29, 31),
        0xD63F0000 | (30 << 5),
        0xA8C00000 | (2 << 15) | (30 << 10) | (31 << 5) | 29,
        ORIGINAL_WORD,
        branch(start + 40, SITE + 4),
    ]
    stub = struct.pack("<11I", *words)
    data[start:start + len(stub)] = stub
    struct.pack_into("<I", data, SITE, branch(SITE, start))
    binary.write_bytes(data)

    ret = start + 8 * 4
    gate_row = f"{ret:#x}\tobs\t{OBS_ID}\t{SITE:#x}"
    gate_text = gates.read_text()
    if gate_row not in gate_text.splitlines():
        gates.write_text(gate_text.rstrip("\n") + "\n" + gate_row + "\n")

    obs_row = f"{SITE:#x}\t{OBS_ID}\t{ORIGINAL_WORD:08x}\tDarksiders II native touch camera"
    obs_text = obs.read_text()
    if obs_row not in obs_text.splitlines():
        obs.write_text(obs_text.rstrip("\n") + "\n" + obs_row + "\n")

    new_hash = hashlib.sha256(data).hexdigest()
    manifest_path = root / "extract-manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text())
        for module in manifest.get("modules", []):
            if module.get("module") == "main":
                module["sha256"] = new_hash
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")

    print(
        f"PATCH_OK build={BUILD_ID} site={SITE:#x} stub={start:#x} "
        f"ret={ret:#x} bytes={len(stub)} sha256={new_hash}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extracted", type=Path, help="extract_ipa_modules.py output folder")
    patch(parser.parse_args().extracted)
