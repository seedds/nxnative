#!/usr/bin/env python3
"""Post-build analysis for an NxNative build (stdlib only).

Usage:  python scripts/post_build_analysis.py NxNative.ipa RomFS.img build-logs/ [--out DIR]

Writes analysis-report.md and analysis-report.json (default: <ipa folder>/analysis-reports/).
It reads only the IPA, the RomFS image and the collected logs/survey; it never touches keys.
"""
import argparse, hashlib, json, plistlib, re, struct, sys, zipfile
from pathlib import Path

PATTERN = re.compile(r"\[RED\]|\berror\b|\bfail|\bwarn|unsupported|unimplemented|missing|abort|fatal|crash|not found|mismatch", re.I)
SKIP_NAMES = {"prod.keys", "title.keys"}
MACHO = {0xFEEDFACF: "arm64/x86_64 Mach-O (64-bit)", 0xCAFEBABE: "fat Mach-O", 0xBEBAFECA: "fat Mach-O"}
MAX_FINDINGS, MAX_SURVEY_LINES = 200, 400


def human(n):
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or u == "TiB":
            return f"{n:.1f} {u}" if u != "B" else f"{n} B"
        n /= 1024


def analyze_ipa(path):
    out = {"path": str(path), "exists": path.is_file()}
    if not out["exists"]:
        return out
    out["size"] = path.stat().st_size
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        out["entries"] = len(infos)
        out["uncompressed"] = sum(i.file_size for i in infos)
        out["largest"] = [(i.filename, i.file_size) for i in sorted(infos, key=lambda i: -i.file_size)[:15]]
        apps = sorted({i.filename.split("/")[1] for i in infos if i.filename.startswith("Payload/") and i.filename.count("/") >= 2 and i.filename.split("/")[1].endswith(".app")})
        out["apps"] = apps
        dirs = {}
        for i in infos:
            parts = i.filename.split("/")
            if len(parts) > 3 and parts[0] == "Payload":
                dirs[parts[2]] = dirs.get(parts[2], 0) + i.file_size
        out["app_top_level_sizes"] = sorted(dirs.items(), key=lambda kv: -kv[1])[:20]
        out["romfs_inside_ipa"] = [i.filename for i in infos if "romfs" in i.filename.lower() and i.file_size > 1 << 20]
        for i in infos:
            if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", i.filename):
                try:
                    p = plistlib.loads(z.read(i))
                    out["info_plist"] = {k: p.get(k) for k in ("CFBundleIdentifier", "CFBundleName", "CFBundleShortVersionString", "CFBundleVersion", "MinimumOSVersion", "UIDeviceFamily", "UIRequiredDeviceCapabilities") if k in p}
                except Exception as e:
                    out["info_plist_error"] = repr(e)
        macho = []
        for i in infos:
            if i.file_size >= 4 and i.filename.count("/") == 2:
                with z.open(i) as f:
                    magic = struct.unpack("<I", f.read(4).ljust(4, b"\0"))[0]
                if magic in MACHO:
                    macho.append((i.filename, i.file_size, MACHO[magic]))
        out["macho"] = macho
    return out


def analyze_romfs(path):
    out = {"path": str(path), "exists": path.is_file()}
    if not out["exists"]:
        return out
    out["size"] = path.stat().st_size
    h = hashlib.sha256()
    with path.open("rb") as f:
        head = f.read(64)
        out["head_hex"] = head.hex()
        out["head_all_zero"] = not any(head)
        h.update(head)
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    out["sha256"] = h.hexdigest()
    return out


def analyze_logs(root):
    out = {"path": str(root), "exists": root.is_dir(), "files": [], "survey": {}, "findings": []}
    if not out["exists"]:
        return out
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name.lower() in SKIP_NAMES or p.suffix.lower() == ".keys":
            continue
        rel = str(p.relative_to(root))
        out["files"].append((rel, p.stat().st_size))
        if p.suffix.lower() not in (".md", ".txt", ".log", ".tsv", ".json", ""):
            continue
        try:
            lines = p.read_text(errors="replace").splitlines()
        except OSError:
            continue
        if p.name == "survey.md":
            out["survey"][rel] = lines[:MAX_SURVEY_LINES] + ([f"... ({len(lines) - MAX_SURVEY_LINES} more lines)"] if len(lines) > MAX_SURVEY_LINES else [])
            continue
        for n, line in enumerate(lines, 1):
            if PATTERN.search(line) and len(out["findings"]) < MAX_FINDINGS:
                out["findings"].append((rel, n, line.strip()[:300]))
    return out


def render_md(r):
    L = ["# NxNative build analysis", ""]
    ipa, rom, logs = r["ipa"], r["romfs"], r["logs"]
    L += ["## IPA", ""]
    if not ipa["exists"]:
        L.append("IPA not found.")
    else:
        L += [f"- size: {human(ipa['size'])} ({ipa['entries']} entries, {human(ipa['uncompressed'])} uncompressed)",
              f"- app bundle(s): {', '.join(ipa['apps']) or 'none found'}"]
        for k, v in ipa.get("info_plist", {}).items():
            L.append(f"- {k}: {v}")
        if ipa["romfs_inside_ipa"]:
            L.append(f"- RomFS-like files inside the IPA: {', '.join(ipa['romfs_inside_ipa'])}")
        else:
            L.append("- no RomFS inside the IPA (expected with --romfs separate)")
        L += ["", "Top-level folders in the app bundle by size:", ""]
        L += [f"- `{n}`: {human(s)}" for n, s in ipa["app_top_level_sizes"]]
        L += ["", "Mach-O files in the app root:", ""]
        L += [f"- `{n}`: {human(s)}, {t}" for n, s, t in ipa["macho"]] or ["- none"]
        L += ["", "Largest entries:", ""] + [f"- `{n}`: {human(s)}" for n, s in ipa["largest"]]
    L += ["", "## RomFS.img", ""]
    if not rom["exists"]:
        L.append("RomFS.img not found.")
    else:
        L += [f"- size: {human(rom['size'])}", f"- sha256: `{rom['sha256']}`", f"- first 64 bytes: `{rom['head_hex']}`"]
        if rom["head_all_zero"]:
            L.append("- WARNING: the image starts with 64 zero bytes")
    L += ["", "## Logs and survey", ""]
    if not logs["exists"]:
        L.append("No build-logs folder (nothing was collected).")
    else:
        L += [f"- {len(logs['files'])} files collected"] + [f"  - `{n}` ({human(s)})" for n, s in logs["files"][:60]]
        for name, lines in logs["survey"].items():
            L += ["", f"### {name}", "", "```"] + lines + ["```"]
        L += ["", f"### Lines matching errors/warnings ({len(logs['findings'])} shown)", ""]
        L += [f"- `{f}:{n}` {t}" for f, n, t in logs["findings"]] or ["- none"]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ipa"); ap.add_argument("romfs"); ap.add_argument("logs")
    ap.add_argument("--out")
    a = ap.parse_args()
    out_dir = Path(a.out) if a.out else Path(a.ipa).resolve().parent / "analysis-reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"ipa": analyze_ipa(Path(a.ipa)), "romfs": analyze_romfs(Path(a.romfs)), "logs": analyze_logs(Path(a.logs))}
    (out_dir / "analysis-report.json").write_text(json.dumps(report, indent=2, default=str))
    (out_dir / "analysis-report.md").write_text(render_md(report))
    print(f"Wrote {out_dir}/analysis-report.md and .json")
    return 0 if report["ipa"]["exists"] and report["romfs"]["exists"] else 1


if __name__ == "__main__":
    sys.exit(main())
