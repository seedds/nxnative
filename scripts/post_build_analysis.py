#!/usr/bin/env python3
"""Static post-build inspection. Does not prove that a game boots on iPhone."""
import hashlib, json, plistlib, re, shutil, subprocess, sys, zipfile
from datetime import datetime, timezone
from pathlib import Path

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()

def scan_logs(root):
    pats = {
        "errors": re.compile(r"\b(error|failed|failure|fatal)\b", re.I),
        "warnings": re.compile(r"\b(warn(?:ing)?|unsupported|not implemented|unhandled)\b", re.I),
        "graphics": re.compile(r"\b(shader|spir-v|spirv|metal|pipeline|vulkan|nvn)\b", re.I),
        "memory": re.compile(r"\b(memory|heap|allocation|out of memory|oom)\b", re.I),
    }
    found = {k: [] for k in pats}
    files = [p for p in root.rglob("*") if p.is_file()] if root.exists() else []
    for p in files:
        try:
            if p.stat().st_size > 20 * 1024 * 1024: continue
            for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
                for key, pat in pats.items():
                    if pat.search(line) and len(found[key]) < 80:
                        found[key].append(f"{p.relative_to(root)}:{n}: {line[:350]}")
        except OSError:
            pass
    return {"file_count": len(files), "matches": found}

def main():
    if len(sys.argv) != 4:
        raise SystemExit("usage: post_build_analysis.py IPA ROMFS LOGS_DIR")
    ipa, romfs, logs = map(Path, sys.argv[1:])
    out = ipa.parent / "analysis-reports"
    out.mkdir(parents=True, exist_ok=True)
    checks, details = [], {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "Static artifact inspection only; no game launch or device runtime test."
    }
    def add(name, ok, detail, fail="FAIL"):
        checks.append({"check": name, "status": "PASS" if ok else fail, "detail": str(detail)})
    add("IPA exists", ipa.is_file() and ipa.stat().st_size > 0,
        f"{ipa.stat().st_size:,} bytes" if ipa.exists() else "Missing")
    if ipa.is_file() and ipa.stat().st_size:
        try:
            with zipfile.ZipFile(ipa) as z:
                bad = z.testzip()
                names = z.namelist()
                apps = sorted({n.split("/", 2)[1] for n in names
                    if n.startswith("Payload/") and n.count("/") >= 2 and n.split("/", 2)[1].endswith(".app")})
                add("IPA ZIP integrity", bad is None, f"Bad member: {bad}" if bad else f"{len(names)} entries")
                add("Payload app bundle", bool(apps), ", ".join(apps) if apps else "Payload/*.app missing")
                details["ipa_entries"] = len(names)
                if apps:
                    base = "Payload/" + apps[0] + "/"
                    info = base + "Info.plist"
                    if info in names:
                        plist = plistlib.loads(z.read(info))
                        add("Info.plist", True, plist.get("CFBundleIdentifier", "Bundle ID missing"))
                        exe = base + str(plist.get("CFBundleExecutable", ""))
                        add("Main executable exists", exe in names, exe)
                        if exe in names:
                            tmp = out / "main-executable"
                            tmp.write_bytes(z.read(exe))
                            lipo = shutil.which("lipo")
                            p = subprocess.run([lipo, "-archs", str(tmp)], capture_output=True, text=True) if lipo else None
                            arch = (p.stdout or p.stderr).strip() if p else "lipo unavailable"
                            details["executable_architectures"] = arch
                            add("Executable arm64", bool(p and "arm64" in arch.split()), arch)
                            tmp.unlink(missing_ok=True)
                    else:
                        add("Info.plist", False, "Missing " + info)
        except Exception as e:
            add("IPA readable", False, repr(e))
    else:
        add("IPA ZIP integrity", False, "IPA missing")
        add("Payload app bundle", False, "Not inspected")
    if romfs.is_file() and romfs.stat().st_size:
        details["romfs_bytes"] = romfs.stat().st_size
        details["romfs_sha256"] = digest(romfs)
        with romfs.open("rb") as f: head = f.read(16)
        add("Separate RomFS", True, f"{romfs.stat().st_size:,} bytes")
        add("RomFS header readable", len(head) == 16, head.hex())
    else:
        add("Separate RomFS", False, "Missing or empty")
    log_info = scan_logs(logs)
    details["log_scan"] = log_info
    add("Build logs collected", log_info["file_count"] > 0, f"{log_info['file_count']} files", "WARNING")
    surveys = sorted(logs.rglob("survey.md")) if logs.exists() else []
    details["survey_files"] = [str(p.relative_to(logs)) for p in surveys]
    add("Survey available", bool(surveys), ", ".join(details["survey_files"]) if surveys else "May be normal for registered game profile", "WARNING")
    add("Code signing", False, "Unsigned IPA is expected; signing/sideloading is still required", "INFO")
    statuses = [c["status"] for c in checks]
    result = "FAIL" if "FAIL" in statuses else "PASS_WITH_WARNINGS" if "WARNING" in statuses else "PASS"
    details["overall_static_result"], details["checks"] = result, checks
    (out / "analysis-report.json").write_text(json.dumps(details, indent=2, ensure_ascii=False) + "\n")
    lines = ["# NxNative Post-Build Analysis", "", f"Generated: {details['generated_utc']}",
        f"Static result: **{result}**", "",
        "> Static checks only. This does not launch the game, validate rendering, or prove iPhone runtime compatibility.", "",
        "| Check | Result | Details |", "|---|---|---|"]
    for c in checks:
        lines.append("| " + c["check"] + " | **" + c["status"] + "** | " + c["detail"].replace("|", "/") + " |")
    lines += ["", "## Log findings", ""]
    for key, matches in log_info["matches"].items():
        lines += ["### " + key.title(), ""]
        lines += ["- " + m.replace("|", "/") for m in matches[:40]] or ["- No matches."]
        lines.append("")
    lines += ["## Survey files", ""] + (["- " + p for p in details["survey_files"]] or ["- No survey collected."])
    (out / "analysis-report.md").write_text("\n".join(lines) + "\n")
    print("Static analysis result:", result)
    print("Reports:", out)
    return 1 if result == "FAIL" else 0

if __name__ == "__main__":
    raise SystemExit(main())
