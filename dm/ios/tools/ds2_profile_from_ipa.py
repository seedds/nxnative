#!/usr/bin/env python3
"""Reconstruct the build profile and tables needed to rebuild the supplied Darksiders II IPA."""
import argparse
import json
import re
import shutil
import zipfile
from pathlib import Path

TITLE_ID = "010071800BA98000"
BUILD_ID = "173e2edea9e5d9408b125f2cb3436422"
TABLES = (
    "shader_facts.tsv", "shader_map.tsv", "shader_map.tsv.conflicts.tsv",
    "shader_pairs.tsv", "pso_pairs.tsv", "bf_want.tsv", "geo_mesh.tsv",
    "geo_pairs.tsv", "cb_extent.tsv", "c1_full.tsv", "pso_manifest.tsv",
)


def rows(path):
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        k, _, v = line.partition("\t")
        out[k] = v.split("\t") if v else [""]
    return out


def one(data, key, default=None):
    vals = data.get(key)
    return vals[0] if vals else default


def onoff(value, zero, one_):
    return one_ if value == "1" else zero


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ipa", type=Path)
    ap.add_argument("profile_root", type=Path)
    ap.add_argument("work", type=Path)
    args = ap.parse_args()
    args.profile_root.mkdir(parents=True, exist_ok=True)
    args.work.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(args.ipa) as z:
        names = z.namelist()
        manifests = [n for n in names if n.endswith("/game.manifest.json")]
        if len(manifests) != 1:
            raise SystemExit(f"expected one game manifest, found {len(manifests)}")
        fw = manifests[0].rsplit("/", 1)[0]
        manifest = json.loads(z.read(manifests[0]))
        if manifest.get("title_id", "").upper() != TITLE_ID:
            raise SystemExit("wrong title ID")
        if manifest.get("chain") != "b-e35f77e5041d":
            raise SystemExit("unexpected original shader chain")
        runtime = rows_from_bytes(z.read(f"{fw}/profile.tsv"))
        modules = one(runtime, "modules", "").split()
        if modules != ["main", "subsdk0", "sdk"]:
            raise SystemExit(f"unexpected module order: {modules}")
        profile = []
        def add(key, value):
            if value is not None:
                profile.append(f"{key}\t{value}")
        add("title_id", TITLE_ID)
        add("program_id", one(runtime, "program_id"))
        add("name", one(runtime, "name"))
        add("package", manifest.get("package_version", "v0"))
        add("romfs_marker", one(runtime, "romfs_marker"))
        add("modules", " ".join(modules))
        for key in ("mem_reserve", "mem_alias", "mem_alias_align", "mem_stack",
                    "app_pool", "mem_used", "sys_resource"):
            add(key, one(runtime, key))
        add("present_interval", {"0": "game", "1": "display"}.get(one(runtime, "present_interval")))
        add("core_preempt", onoff(one(runtime, "core_preempt"), "off", "on"))
        add("fps_target", one(runtime, "fps_target", "0"))
        add("fps_hold", onoff(one(runtime, "fps_hold"), "off", "on"))
        add("present_snap", onoff(one(runtime, "present_snap"), "off", "on"))
        add("pad_layout", {"0": "simple", "1": "full", "2": "touch"}.get(one(runtime, "pad_layout")))
        add("op_mode", {"0": "handheld", "1": "console"}.get(one(runtime, "op_mode")))
        add("perf_mode", {"0": "follow", "1": "boost"}.get(one(runtime, "perf_mode")))
        pools = [one(runtime, k) for k in ("snowdrop_large", "snowdrop_512k", "snowdrop_64k")]
        if all(pools):
            mb = [int(x, 0) // (1024 * 1024) for x in pools]
            add("snowdrop_pools", " ".join(map(str, mb)))
        add("ue_texture_pool", one(runtime, "ue_texture_pool", "0"))
        add("shader_versions", "v0")
        shader_skip = one(runtime, "shader_key_skip", "0x0+0x0")
        if shader_skip != "0x0+0x0":
            add("shader_key_skip", shader_skip)

        build_ids = {}
        for module in modules:
            p = f"{fw}/dm/{module}.fixups.tsv"
            if p not in names:
                raise SystemExit(f"missing fixups table: {p}")
            raw = z.read(p).decode("utf-8", "replace")
            match = re.search(r"^# BUILD_ID\s+([0-9a-fA-F]+)\s*$", raw, re.M)
            if match:
                build_ids[module] = match.group(1).lower()
        if build_ids.get("main") != BUILD_ID:
            raise SystemExit("main build ID mismatch")
        display_values = runtime.get("display_version", [BUILD_ID, "1.0.0"])
        display = display_values[-1] if len(display_values) > 1 else "1.0.0"
        add("build", "\t".join([display, display] + [f"{m}={build_ids[m]}" for m in modules if m in build_ids]))
        add("app_category", "public.app-category.games")
        (args.profile_root / "game.tsv").write_text("\n".join(profile) + "\n", encoding="utf-8")

        for table in TABLES:
            p = f"{fw}/dm/{table}"
            if p in names:
                (args.profile_root / table).write_bytes(z.read(p))
        # The runtime resources stay external, as in the supplied IPA. Only metadata and a marker are used during the build.
        for src, dst in (
            (f"{fw}/dm/control.nacp", args.work / "data/v0/control.nacp"),
            (f"{fw}/dm/env.txt", args.work / "env.txt"),
            ("Payload/DmShell.app/icon.png", args.work / "icon.png"),
            ("Payload/DmShell.app/dm/font/standard.ttf", args.work / "standard.ttf"),
        ):
            if src in names:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(z.read(src))
        (args.work / "data/v0/RomFS/media").mkdir(parents=True, exist_ok=True)
        (args.work / "data/v0/RomFS/media/media.upak").touch()
        (args.work / "profile-source.json").write_text(json.dumps({
            "manifest": manifest, "modules": modules, "build_ids": build_ids,
            "profile": {k: v for k, v in runtime.items()},
        }, indent=2) + "\n", encoding="utf-8")

    print(f"PROFILE_OK title={TITLE_ID} build={BUILD_ID} modules={','.join(modules)}")
    print(f"PROFILE_DIR={args.profile_root}")
    print(f"WORK_DIR={args.work}")


def rows_from_bytes(raw):
    out = {}
    for line in raw.decode("utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        k, _, v = line.partition("\t")
        out[k] = v.split("\t") if v else [""]
    return out


if __name__ == "__main__":
    main()
