"""The Apple TV steps of build_ipa_from_nsp.py --platform tvos, after the game is prepared (extraction, rewrite, shaders): the signing team and the Apple TV,
the app's launch switches, files bundled for the game's save, xcodebuild, and the install over the network with devicectl.

The Apple TV project itself is build_ipa.sh --prepare-xcode with DM_TVOS=1 (dm/ios/project_tv.yml, dm/ios/SourcesTV). docs/tvos.md describes the target."""
from __future__ import annotations

import json
import plistlib
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

CACHES = 'Library/Caches'


class Error(Exception):
    """Stops the build (build_ipa_from_nsp.py turns it into a BuildError)"""


def _run(cmd, **kw):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kw)


# ---------- Signing ----------

def identity_teams():
    """(team ID, name) of each Apple Development identity in the keychain, in the keychain's order."""
    teams = []
    for line in _run(['security', 'find-identity', '-v', '-p', 'codesigning']).stdout.splitlines():
        m = re.search(r'"(Apple Development: [^"]+)"', line)
        if not m: continue
        pem = _run(['security', 'find-certificate', '-c', m.group(1), '-p']).stdout
        subject = subprocess.run(['openssl', 'x509', '-noout', '-subject'], input=pem, capture_output=True, text=True).stdout
        ou = re.search(r'OU\s*=\s*([A-Z0-9]{10})', subject)
        org = re.search(r'O\s*=\s*([^,/\n]+)', subject)
        if ou and ou.group(1) not in [t for t, _ in teams]:
            teams.append((ou.group(1), org.group(1).strip() if org else m.group(1)))
    return teams


def xcode_teams():
    """(team ID, name) of the teams of the accounts signed in to Xcode."""
    out = _run(['defaults', 'export', 'com.apple.dt.Xcode', '-'])
    try: prefs = plistlib.loads(out.stdout.encode()) if out.returncode == 0 else {}
    except Exception: prefs = {}
    teams = []
    for entries in prefs.get('IDEProvisioningTeamByIdentifier', {}).values():
        for t in entries:
            if t.get('teamID') and t['teamID'] not in [x for x, _ in teams]:
                teams.append((t['teamID'], t.get('teamName', '')))
    return teams


def pick_team(given, unsigned, say):
    """The team xcodebuild signs with: the one given (--team-id / TEAM_ID / DM_TEAM_ID), else the team of the first Apple Development certificate, else of the Xcode account; '' unsigned."""
    if unsigned: return ''
    if given: return given
    teams = identity_teams() or xcode_teams()
    if not teams: raise Error('no signing team: sign in to Xcode (Settings > Accounts), pass --team-id TEAMID, or build with --unsigned')
    if len(teams) > 1: say('signing teams found: ' + ', '.join(f'{t} ({n})' for t, n in teams) + f'; using {teams[0][0]} (--team-id chooses another)')
    else: say(f'signing team {teams[0][0]} ({teams[0][1]})')
    return teams[0][0]


# ---------- The Apple TV ----------

def devicectl_json(*args):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / 'out.json'
        _run(['xcrun', 'devicectl', *args, '--quiet', '--json-output', out])
        return json.loads(out.read_text()) if out.is_file() else {}


def pick_device(given, say):
    """The Apple TV to install on: the UDID given, or (given 'auto') the only paired one Xcode knows."""
    tvs = []
    for d in devicectl_json('list', 'devices').get('result', {}).get('devices', []):
        hw, conn = d.get('hardwareProperties', {}), d.get('connectionProperties', {})
        if hw.get('deviceType') == 'appleTV' and hw.get('reality', 'physical') == 'physical':
            tvs.append((hw.get('udid'), d.get('deviceProperties', {}).get('name', ''), hw.get('productType', ''), conn.get('pairingState')))
    if given != 'auto':
        if not any(u == given for u, *_ in tvs):
            say(f'{given} is not among the paired Apple TVs Xcode knows ({", ".join(u for u, *_ in tvs) or "none"}); trying it all the same')
        return given
    paired = [t for t in tvs if t[3] == 'paired']
    if not paired: raise Error('no paired Apple TV: pair it in Xcode (Window > Devices and Simulators), or pass --install=<UDID>')
    if len(paired) > 1: raise Error('several Apple TVs: choose one with --install=<UDID>:\n  ' + '\n  '.join(f'{u}  {n} ({p})' for u, n, p, _ in paired))
    u, n, p, _ = paired[0]
    say(f'Apple TV {n} ({p}), {u}')
    return u


# ---------- The app ----------

def write_env(path, base_file, profile_dirs, mode, extra, say):
    """The app's launch switches (its bundled dm/env.txt), later ones winning: the build's environment file (--env-file / DM_ENV_FILE, DM_MOTION), DM_OPMODE from --mode,
    the game profile's tvos_env.txt (dm/games/<title ID>/tvos_env.txt: what the game needs on an Apple TV), then each --env KEY=VALUE"""
    sources = [Path(base_file).expanduser().read_text(errors='replace')] if base_file else []
    sources.append(f'DM_OPMODE={"0" if mode == "handheld" else "1"}')   # handheld: player 1 is the console's own controller, and split screen asks to detach it
    sources += [(d / 'tvos_env.txt').read_text() for d in profile_dirs if (d / 'tvos_env.txt').is_file()][:1]
    sources.append('\n'.join(extra))
    values = {}
    for text in sources:
        for line in text.splitlines():
            k, eq, v = line.strip().partition('=')
            if k.strip() and eq and not k.startswith('#'): values[k.strip()] = v.strip()
    path.write_text('# Written by build_ipa_from_nsp.py --platform tvos\n' + ''.join(f'{k}={v}\n' for k, v in values.items()))
    say('app switches: ' + ' '.join(f'{k}={v}' for k, v in values.items()))
    return path


def stage_save_files(sources, dest, say):
    """--save-files: files, folders and packs laid out as the game's save holds them (scripts/tv_save.py layout) in the project's Gen/dm/save-files, which the app copies into the save
    at its start (SourcesTV/TVSaves.m front_save_seed). Without sources the folder is removed, and the app copies nothing."""
    import tv_save
    if not sources:
        if dest.exists(): shutil.rmtree(dest)
        return
    try: n = tv_save.layout(sources, dest, say)
    except (tv_save.Error, OSError, zipfile.BadZipFile) as e: raise Error(f'--save-files: {e}') from e
    if not n: raise Error('--save-files: no files in what it names')


def xcodebuild_cmd(project, derived, device, team):
    """The xcodebuild command for the Apple TV project (its only scheme), Release, signed automatically for team, or unsigned without one."""
    schemes = sorted(p.stem for p in (project / 'DmIOS.xcodeproj/xcshareddata/xcschemes').glob('*.xcscheme'))
    if not schemes: raise Error(f'the Apple TV project has no scheme: {project}')
    cmd = ['xcodebuild', '-project', project / 'DmIOS.xcodeproj', '-scheme', schemes[0], '-configuration', 'Release',
           '-destination', f'platform=tvOS,id={device}' if device else 'generic/platform=tvOS', '-derivedDataPath', derived]
    cmd += ['-allowProvisioningUpdates', f'DEVELOPMENT_TEAM={team}'] if team else ['CODE_SIGNING_ALLOWED=NO']
    return cmd + ['build']


def built_app(derived):
    return derived / 'Build/Products/Release-appletvos/DmIOS.app'


def _caches(device, bundle):
    return {f.get('relativePath'): f.get('metadata', {}).get('size') for f in devicectl_json('device', 'info', 'files', '--device', device, '--domain-type', 'appDataContainer',
            '--domain-identifier', bundle, '--subdirectory', CACHES).get('result', {}).get('files', [])}


def install(device, app, bundle, romfs, separate, clean, launch, say):
    """Installs the app (after uninstalling it with clean: that deletes its saves), sends the game files into Library/Caches when they are separate and changed, and starts it with launch."""
    if clean:
        say(f'uninstalling {bundle} (its saves go with it)')
        _run(['xcrun', 'devicectl', 'device', 'uninstall', 'app', '--device', device, bundle])
    r = _run(['xcrun', 'devicectl', 'device', 'install', 'app', '--device', device, app])
    if r.returncode: raise Error('the install failed:\n' + r.stderr.strip()[-1500:])
    say('app installed')
    if not separate:
        say('the game files are in the app (a copy an earlier build sent to Library/Caches is deleted by the app at its next start)')
    else:
        size = Path(romfs).stat().st_size
        if _caches(device, bundle).get('romfs.img') == size: say('the game files are already on the Apple TV')
        else:
            say(f'sending the game files ({size / 2**30:.2f} GB); this takes a few minutes over the network')
            for attempt in range(1, 4):
                r = _run(['xcrun', 'devicectl', 'device', 'copy', 'to', '--device', device, '--domain-type', 'appDataContainer', '--domain-identifier', bundle,
                          '--source', romfs, '--destination', f'{CACHES}/romfs.img'])
                got = _caches(device, bundle).get('romfs.img')
                if r.returncode == 0 and got == size: say('game files sent'); break
                say(f'try {attempt} did not finish ({(got or 0) / 2**20:.0f} of {size / 2**20:.0f} MB): {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""}')
            else: raise Error('the game files did not reach the Apple TV. Check its free storage (Settings > General > Usage): the game needs its size plus about 2 GB while it runs')
    if launch:
        _run(['xcrun', 'devicectl', 'device', 'process', 'launch', '--device', device, '--terminate-existing', bundle])
        say('started')
    say(f'log after a run: xcrun devicectl device copy from --device {device} --domain-type appDataContainer --domain-identifier {bundle} --source {CACHES}/log.txt --destination log.txt')
