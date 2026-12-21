#!/usr/bin/env python3
"""Recover embedded 64-bit rewritten game modules and tables from an nxnative IPA.

The iOS packer stores guest module images in Mach-O sections of the game's
DmGame framework. This tool reconstructs the .patched.bin files expected by
dm/ios/tools/gen_embed.py, without requiring the original NSP again.

It does not extract RomFS or iOS Metal shader libraries.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
import re
import shutil
import struct
import sys
import zipfile
from pathlib import Path

PAGE = 0x4000
MH_MAGIC_64 = 0xFEEDFACF
LC_SEGMENT_64 = 0x19


def align_up(value: int, alignment: int = PAGE) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def macho_sections(data: bytes) -> dict[tuple[str, str], bytes]:
    """Return non-empty Mach-O section contents keyed by (segment, section)."""
    if len(data) < 32:
        raise ValueError("Mach-O is truncated")
    magic, _, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IiiIIIII", data, 0)
    if magic != MH_MAGIC_64:
        raise ValueError(f"expected little-endian 64-bit Mach-O, got {magic:#x}")

    sections: dict[tuple[str, str], bytes] = {}
    offset = 32
    for _ in range(ncmds):
        if offset + 8 > len(data):
            raise ValueError("Mach-O load command extends beyond file")
        command, command_size = struct.unpack_from("<II", data, offset)
        if command_size < 8 or offset + command_size > len(data):
            raise ValueError("invalid Mach-O load command size")
        if command == LC_SEGMENT_64:
            if command_size < 72:
                raise ValueError("short LC_SEGMENT_64")
            section_count = struct.unpack_from("<I", data, offset + 64)[0]
            if 72 + section_count * 80 > command_size:
                raise ValueError("section table exceeds LC_SEGMENT_64")
            for index in range(section_count):
                start = offset + 72 + index * 80
                section_name = data[start:start + 16].split(b"\0", 1)[0].decode("ascii")
                segment_name = data[start + 16:start + 32].split(b"\0", 1)[0].decode("ascii")
                size = struct.unpack_from("<Q", data, start + 40)[0]
                file_offset = struct.unpack_from("<I", data, start + 48)[0]
                if not size:
                    continue
                if file_offset + size > len(data):
                    raise ValueError(f"section {segment_name},{section_name} exceeds Mach-O")
                key = (segment_name, section_name)
                if key in sections:
                    raise ValueError(f"duplicate Mach-O section {segment_name},{section_name}")
                sections[key] = data[file_offset:file_offset + size]
        offset += command_size

    if offset != 32 + sizeofcmds:
        raise ValueError("Mach-O load-command size mismatch")
    return sections


def parse_fixup_headers(contents: str) -> dict[str, int]:
    return {
        key: int(value, 16)
        for key, value in re.findall(
            r"^# ([A-Z0-9_]+)\s+(-?0x[0-9a-fA-F]+)\s*$", contents, re.M
        )
    }


def extract_module(
    name: str,
    fixups: str,
    fixups_name: str,
    sections: dict[tuple[str, str], bytes],
    output: Path,
) -> dict:
    if re.search(r"^# ARCH\s+(?:0x)?32\b", fixups, re.M):
        raise ValueError(f"{name}: 32-bit translated modules are not supported")

    headers = parse_fixup_headers(fixups)
    missing = {"TEXT_END", "PATCH_OFF"} - headers.keys()
    if missing:
        raise ValueError(f"{name}: fixups table lacks {sorted(missing)}")

    x0 = sections.get(("__TEXT", f"__dm{name}x0"))
    x1 = sections.get(("__TEXT", f"__dm{name}x1"))
    writable = sections.get((f"__DM{name}W", "__img"))
    if x0 is None or x1 is None or writable is None:
        raise ValueError(f"{name}: expected x0, writable __img and x1 Mach-O sections")

    x0_size = align_up(headers["TEXT_END"])
    if len(x0) != x0_size:
        raise ValueError(
            f"{name}: x0 size {len(x0):#x} != aligned TEXT_END {x0_size:#x}"
        )

    if headers["PATCH_OFF"] >= 0:
        expected_writable = headers["PATCH_OFF"] - x0_size
        if expected_writable < 0 or len(writable) != expected_writable:
            raise ValueError(
                f"{name}: writable section size {len(writable):#x} "
                f"!= expected {expected_writable:#x}"
            )
        parts = [x0, writable, x1]
        if sections.get(("__TEXT", f"__dm{name}x2")):
            raise ValueError(f"{name}: unexpected x2 section for non-negative PATCH_OFF")
    else:
        file_image_len = headers.get("FILE_IMAGE_LEN")
        if file_image_len is None or len(writable) != file_image_len - x0_size:
            raise ValueError(f"{name}: negative PATCH_OFF has inconsistent FILE_IMAGE_LEN")
        parts = [x0, writable, x1]
        x2 = sections.get(("__TEXT", f"__dm{name}x2"))
        if x2:
            parts.append(x2)

    image = b"".join(parts)
    output.mkdir(parents=True, exist_ok=True)
    (output / f"{name}.patched.bin").write_bytes(image)
    (output / fixups_name).write_text(fixups, encoding="utf-8")
    return {
        "module": name,
        "size": len(image),
        "sha256": hashlib.sha256(image).hexdigest(),
        "sections": {
            "x0": len(x0),
            "w": len(writable),
            "x1": len(x1),
            "x2": len(parts[3]) if len(parts) > 3 else 0,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipa", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--keep-existing",
        action="store_true",
        help="do not clear output/patched and output/dm before extraction",
    )
    args = parser.parse_args()
    if not args.ipa.is_file():
        parser.error(f"IPA not found: {args.ipa}")

    output = args.output.resolve()
    patched = output / "patched"
    dm_output = output / "dm"
    if not args.keep_existing:
        shutil.rmtree(patched, ignore_errors=True)
        shutil.rmtree(dm_output, ignore_errors=True)

    with zipfile.ZipFile(args.ipa) as archive:
        names = set(archive.namelist())
        selected = None
        for info_name in sorted(n for n in names if n.endswith(".framework/Info.plist")):
            info = plistlib.loads(archive.read(info_name))
            executable = info.get("CFBundleExecutable")
            if not executable:
                continue
            framework = info_name.rsplit("/", 1)[0]
            binary_name = f"{framework}/{executable}"
            if binary_name not in names or f"{framework}/dm/main.fixups.tsv" not in names:
                continue
            selected = (framework, binary_name, info)
            break
        if selected is None:
            raise ValueError("no DmGame framework with dm/main.fixups.tsv found in IPA")

        framework, binary_name, info = selected
        dm_prefix = f"{framework}/dm/"
        fixups_names = sorted(
            n for n in names if n.startswith(dm_prefix) and n.endswith(".fixups.tsv")
        )
        if not fixups_names:
            raise ValueError("game framework contains no module fixups tables")

        sections = macho_sections(archive.read(binary_name))
        patched.mkdir(parents=True, exist_ok=True)
        dm_output.mkdir(parents=True, exist_ok=True)
        modules = []
        for fixups_path in fixups_names:
            module = fixups_path[len(dm_prefix):-len(".fixups.tsv")]
            if "/" in module:
                continue
            modules.append(
                extract_module(
                    module,
                    archive.read(fixups_path).decode("utf-8"),
                    fixups_path.rsplit("/", 1)[-1],
                    sections,
                    patched,
                )
            )

        # Keep the profile's tables and metadata together for a later rebuild.
        for name in sorted(names):
            if name.startswith(dm_prefix) and not name.endswith("/"):
                relative = name[len(dm_prefix):]
                destination = dm_output / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(name))

        manifest = {
            "framework": framework.rsplit("/", 1)[-1],
            "executable": info.get("CFBundleExecutable"),
            "bundle_identifier": info.get("CFBundleIdentifier"),
            "modules": modules,
            "not_extracted": ["RomFS", "iOS Metal shader libraries"],
        }

    output.mkdir(parents=True, exist_ok=True)
    (output / "extract-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"extract_ipa_modules: {error}", file=sys.stderr)
        raise SystemExit(1) from error
