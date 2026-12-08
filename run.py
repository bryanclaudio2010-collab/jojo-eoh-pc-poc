#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Prepares a PS4 game's executable and starts bb-probe.exe.

BB_GAME_DIR   the game folder (the one with eboot.bin, sce_sys and sce_module)
BB_EXE        game or an executable name in that folder (default game: eboot.bin)
BB_USER_DIR   saves and shader caches (default user/ beside this script)
Extra arguments go to bb-probe. When the game starts another executable (sceSystemServiceLoadExec),
that one is prepared and started in its place.
The in-game "Apply and restart" runs this script again through BB_RESTART_COMMAND;
`--after PID` waits for the previous game process to end first (its GPU device and memory).
"""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys


class _QuietStream:
    """stdout/stderr that never fail: started without a usable console (the launcher, Steam, a game switch
    from the collection menu), a print raised OSError [Errno 22] and the game switch stopped (upstream #830)."""

    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        try:
            return self.stream.write(text) if self.stream else len(text)
        except (OSError, ValueError):
            return len(text)

    def flush(self):
        try:
            if self.stream:
                self.stream.flush()
        except (OSError, ValueError):
            pass

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def __bool__(self):
        return bool(self.stream)


# No stream at all (pythonw): left as None, which print() already skips and main()'s `if stream:` checks.
sys.stdout = _QuietStream(sys.stdout) if sys.stdout else sys.stdout
sys.stderr = _QuietStream(sys.stderr) if sys.stderr else sys.stderr

PORT = Path(__file__).resolve().parent
sys.path.insert(0, str(PORT / 'scripts'))
EXECUTABLES = {'game': 'eboot.bin'}
LOADEXEC_EXIT = 101  # runtime_services.c: the game asked for another executable


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def wait_for(pid):
    kernel32 = ctypes.windll.kernel32
    SYNCHRONIZE = 0x00100000
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if handle:
        kernel32.WaitForSingleObject(handle, 30000)
        kernel32.CloseHandle(handle)


def no_console():
    """Started without a console (the launcher): console programs must not open their own."""
    return 0 if ctypes.windll.kernel32.GetConsoleWindow() else subprocess.CREATE_NO_WINDOW


def run_script(name, *args):
    # Inside the packaged executable (PyInstaller) the executable runs scripts itself.
    script = ['--script'] if getattr(sys, 'frozen', False) else []
    command = [sys.executable, *script, str(PORT / 'scripts' / name), *map(str, args)]
    # stdin given: the output handles are passed explicitly (a windowed child would get none).
    result = subprocess.run(command, stdin=subprocess.DEVNULL, creationflags=no_console())
    if result.returncode:
        sys.exit(result.returncode)


def find_executable(name):
    """bin/ (packaged), else out/ (built with build.sh)."""
    for candidate in (PORT / 'bin' / name, PORT / 'out' / name):
        if candidate.is_file():
            return candidate
    return None


def executable_name(value):
    return EXECUTABLES.get(value.lower(), value) if value else EXECUTABLES['game']


def locate(env, name):
    """(folder, executable file): the executable in BB_GAME_DIR."""
    folder = env.get('BB_GAME_DIR', '')
    return (Path(folder), name) if folder else (None, name)


def prepare(game, exe, out):
    """boot-linked.bin for one executable, kept until the executable or the scripts change."""
    out.mkdir(parents=True, exist_ok=True)
    linked = out / 'boot-linked.bin'
    # Which executable the files in out/ were made from: another folder (a per-game one) needs a new run.
    stamp, source = out / 'source.txt', str(game / exe)
    sources = [game / exe, *(PORT / 'scripts').glob('*.py'),
               *(game / 'sce_module').glob('*.prx')]
    if linked.is_file() and all(linked.stat().st_mtime >= s.stat().st_mtime for s in sources):
        if not stamp.is_file():
            stamp.write_text(source, encoding='utf-8')
        if stamp.read_text(encoding='utf-8', errors='replace') == source:
            return
    print(f'Preparing {exe} ...')
    run_script('prepare.py', game, '--out', out, '--exe', exe)
    run_script('link_modules.py', game, '--out', out, '--exe', exe)
    stamp.write_text(source, encoding='utf-8')


def isa_rewrite_args(probe, out):
    """['--isa-rewrite', table] when this CPU lacks instructions the game uses (Intel Sandy and Ivy Bridge:
    BMI1, MOVBE, LZCNT, F16C), else []. bb-probe rewrites those instructions at load time from a table of
    their places (scripts/isa_rewrite.py, needs the Python package iced-x86). BB_FORCE_LEGACY_CPU=1
    does it on any CPU (tests)."""
    check = subprocess.run([str(probe), '--cpu-features'], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors='replace', creationflags=no_console())
    if check.returncode:   # AVX, SSE4.2 or POPCNT missing: bb-probe has shown why
        sys.stderr.write(check.stderr)
        sys.exit(check.returncode)
    missing = check.stdout.strip()
    if not missing.startswith('CPU: missing'):
        return []
    print(f"{missing}; the game's instructions of those sets are rewritten at load time", flush=True)
    table, linked = out / 'isa-rewrite.bin', out / 'boot-linked.bin'
    if not table.is_file() or table.stat().st_mtime < max(linked.stat().st_mtime, (PORT / 'scripts' / 'isa_rewrite.py').stat().st_mtime):
        try:
            run_script('isa_rewrite.py', linked, '--out', out)
        except SystemExit:
            if missing == 'CPU: missing MOVBE' and not os.environ.get('BB_FORCE_LEGACY_CPU'):
                return []   # AMD FX without iced-x86: bb-probe emulates its MOVBE in the fault handler, as before
            fail(f'{missing}\nThe game needs its instructions rewritten for this processor, which needs the Python '
                 'package iced-x86 (pip install iced-x86) in the Python that runs this script.')
    return ['--isa-rewrite', table]


def adopt_saves_cache(old, new):
    """Up to 0.3.6.31 the shader cache lived in the saves folder (old); now it lives in the install (new). Copy what
    the install lacks from the saves folder once: the game folders (<title id>-<build>) and the shader locations
    (shader_locations_<title id>.txt). Without them the first start rebuilds every shader and, with no saved
    locations, may read all the game files (many minutes on a hard drive). The saves folder keeps its copy for
    older versions. Each folder is copied aside and renamed, so a cut copy is redone next time."""
    import shutil
    try:
        if not old.is_dir() or old.resolve() == new.resolve():
            return
        new.mkdir(parents=True, exist_ok=True)
        for item in sorted(old.iterdir()):
            target = new / item.name
            if target.exists():
                continue
            if item.is_dir() and '.' not in item.name:
                print(f'Shader cache: copying {item.name} from the saves folder ...', flush=True)
                partial = new / f'{item.name}.copying'
                shutil.rmtree(partial, ignore_errors=True)
                shutil.copytree(item, partial)
                partial.rename(target)
            elif item.is_file() and item.name.startswith('shader_locations_') and item.suffix == '.txt':
                shutil.copy2(item, target)
                print(f'Shader cache: copied {item.name} from the saves folder', flush=True)
    except OSError as error:
        print(f'Shader cache: could not copy from the saves folder ({error}); the shaders are built again',
              flush=True)


def main():
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == '--after':
        wait_for(int(args[1]))
        args = args[2:]
    os.chdir(PORT)
    # Paths and titles can hold characters the console code page (GBK, ...) lacks: never fail on a print.
    # Pipes (the launcher reads them as UTF-8) get UTF-8; a real console keeps its own encoding.
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(errors='replace', **({} if stream.isatty() else {'encoding': 'utf-8'}))
    env = os.environ
    # Game titles carry "™": the scripts must not fall back to the Windows code page.
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    data = Path(env.get('BB_DATA_DIR', PORT))
    out_root = data / 'out'
    env.setdefault('BB_CONFIG', str(data / 'bbport.ini'))
    # Keyboard, mouse and controller bindings (the launcher's Controls page).
    env.setdefault('BB_INPUT_CONFIG', str(data / 'input.ini'))
    # The renderer hooks of the upscalers (BB_VELOCITY_PS, BB_UPSCALE_BEFORE_CS, BB_HUDLESS_PS, BB_JITTER_PS: shader
    # hashes of the game's own passes, docs/upscaler.md) are per game; none is set here until this game's are known.
    if not env.get('BB_FSR411_DIR') and not (PORT / 'fsr4_411').is_dir() and (data / 'fsr4_411').is_dir():
        env['BB_FSR411_DIR'] = str(data / 'fsr4_411')

    probe = Path(env['BB_PROBE']) if env.get('BB_PROBE') else find_executable('bb-probe.exe')
    if not probe or not probe.is_file():
        fail('bb-probe.exe not found: build it with build.sh (MSYS2 CLANG64) or use a packaged build.')
    # Development builds run from the MSYS2 tree: its CLANG64 DLLs (SDL3, FFmpeg, ...).
    if not (probe.parent / 'SDL3.dll').is_file():
        clang64 = Path(env.get('MSYS2_ROOT', r'C:\msys64')) / 'clang64' / 'bin'
        if clang64.is_dir():
            env['PATH'] = f'{clang64}{os.pathsep}{env.get("PATH", "")}'

    exe = executable_name(env.get('BB_EXE', ''))
    user_dir = Path(env.get('BB_USER_DIR', data / 'user')).resolve()
    user_dir.mkdir(parents=True, exist_ok=True)
    # GPU caches (shaders, pipelines) beside the saves; read before main(), so set here.
    env.setdefault('BB_GPU_USER_DIR', str(user_dir))
    # The shader cache stays beside this install even when the saves (BB_USER_DIR) are elsewhere: each version of the
    # port keeps its own (BB_GPU_CACHE_DIR overrides).
    if 'BB_GPU_CACHE_DIR' not in env:
        env['BB_GPU_CACHE_DIR'] = str((data / 'user' / 'cache').resolve())
        adopt_saves_cache(user_dir / 'cache', Path(env['BB_GPU_CACHE_DIR']))
    env.setdefault('BB_VBLANK_HZ', '60')
    loadexec = out_root / 'loadexec.txt'
    env['BB_LOADEXEC_FILE'] = str(loadexec)
    guest_argv = None
    while True:
        game, file = locate(env, exe)
        if not game:
            fail('Set BB_GAME_DIR to the game folder (the one with eboot.bin).')
        if not (game / file).is_file():
            fail(f'No {file} in {game}: the game dump is incomplete (extract the game again) or the wrong folder '
                 'is chosen for this game.')
        out = out_root / Path(exe).stem.split('-')[0]
        prepare(game, file, out)
        run_script('content_profile.py', game, '--out', out, '--sku', env.get('BB_CONTENT_SKU', 'full'))
        # Eyes of Heaven's native 60 FPS patch targets the supported EU 1.00 EBOOT.
        # Keep an explicit BB_JOJO_NATIVE60=0 override available for troubleshooting.
        try:
            content = json.loads((out / 'content-profile.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            content = {}
        if content.get('title_id') == 'CUSA04909':
            env.setdefault('BB_WINDOW_DISPLAY', 'primary')
            env.setdefault('BB_JOJO_NATIVE60', '1')
            env['BB_FRAME_GEN'] = 'off'
        # The game's trophy set (sce_sys/trophy/trophy00.trp: its texts in the console language, the icons) for the
        # runtime.
        trophy_dir = out / 'trophy'
        language = env.get('BB_LANGUAGE', '1')
        run_script('trophies.py', game, '--out', trophy_dir, '--lang', language if language.isdigit() else '1')
        this = ['--run'] if getattr(sys, 'frozen', False) else [str(Path(__file__).resolve())]
        env['BB_EXE'] = exe
        # Byte patches for this game (bb-probe --patches, BBPATCH2 files): none in the generic base.
        patches = None
        env['BB_RESTART_COMMAND'] = subprocess.list2cmdline([sys.executable, *this, '--after', str(os.getpid()), *args])
        command = [str(probe), str(out / 'boot-linked.bin'), '--content-profile', str(out / 'content.bin'),
                   '--app0', str(game), '--user', str(user_dir), '--timeout', env.get('BB_TIMEOUT', '0')]
        command += isa_rewrite_args(probe, out)
        if patches:
            command += ['--patches', str(patches)]
        if guest_argv:
            command += ['--guest-argv', str(guest_argv)]
        if (trophy_dir / 'trophies.txt').is_file():
            command += ['--trophies', str(trophy_dir)]
        loadexec.unlink(missing_ok=True)
        # No stdin: an inherited pipe (shells such as Git Bash) cost the game its console output.
        code = subprocess.run([*command, *args], stdin=subprocess.DEVNULL, creationflags=no_console()).returncode
        if code != LOADEXEC_EXIT or not loadexec.is_file():
            return code
        lines = loadexec.read_text(encoding='utf-8', errors='replace').splitlines()
        target = Path(lines[0].replace('\\', '/')).name if lines else ''
        if not target:
            fail('The game asked for another executable without a name.')
        print(f'Switching to {target}')
        exe = target
        # The window of the next executable takes the focus (window.cpp).
        env['BB_RAISE_WINDOW'] = '1'
        # The arguments given to sceSystemServiceLoadExec are the whole argv, argv[0] included (put after the
        # path, the program name became the next executable's first argument). Without arguments the path is
        # argv[0].
        guest_argv = out_root / 'guest-argv.txt'
        guest_argv.write_text('\n'.join(lines[1:] or lines[:1]) + '\n', encoding='utf-8')


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
