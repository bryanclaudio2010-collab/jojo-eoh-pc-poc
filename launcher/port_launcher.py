#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Launcher for a native Windows port of a PS4 game (Tkinter; the generic base, placeholder name).

Chooses the game folder (one setting: the folder with eboot.bin), the display and console options,
and runs run.py with them as environment variables. Launcher options live in
%APPDATA%/ps4port-launcher/settings.json.

Frozen with PyInstaller the same PS4Port.exe also runs the game without the window
(`--play`), run.py (`--run`) and the preparation scripts (`--script`), so a packaged port
needs no Python installation.
"""
import copy
import ctypes
import json
import os
from pathlib import Path
import queue
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
import zipfile

FROZEN = getattr(sys, 'frozen', False)
PORT_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PORT_DIR / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import trophies  # noqa: E402  (scripts/trophies.py: the game's trophy list)
import port_i18n

DATA_DIR = Path(os.environ.get('BB_DATA_DIR', PORT_DIR))
# expanduser, not Path.home(): started without USERPROFILE or HOME, the launcher still opens.
CONFIG_DIR = Path(os.environ.get('APPDATA') or os.path.expanduser('~')) / 'ps4port-launcher'
CONFIG_FILE = CONFIG_DIR / 'settings.json'
# Portable (Game page): the launcher's settings live in this file next to the launcher instead of %APPDATA%;
# the file being there is the switch.
PORTABLE_FILE = DATA_DIR / 'launcher_settings.json'
if PORTABLE_FILE.is_file():
    CONFIG_DIR, CONFIG_FILE = DATA_DIR, PORTABLE_FILE
NAME = 'PS4 Port'  # placeholder until the port has a name
# This build (release tags would be v<VERSION>; their digits are compared).
VERSION = '0.0.1-jojo'
# No releases yet: no update check, no releases page.
RELEASES_API = ''
RELEASES_PAGE = ''
UPDATES = False
UPDATE_DIR = Path(tempfile.gettempdir()) / 'ps4port-update'
# Never copied over an installation by an update (the package does not hold them either).
USER_FILES = ('user', 'out', 'art', 'bbport.ini', 'input.ini', 'last_run.log', 'launcher_settings.json')
MAX_LOG_LINES = 6000
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

# The game's executable in the game folder (run.py starts BB_EXE from BB_GAME_DIR).
GAME_EXE = 'eboot.bin'
PORTABLE_HINT = "The launcher's own settings are kept in launcher_settings.json next to the launcher instead of your Windows user profile (%APPDATA%), so the folder can be moved or copied to another PC with them. Saves and shaders are kept here already, unless you chose another Saves folder above."
# Console language (system parameter 1), as the PS4 numbers them.
LANGUAGES = [('1', 'English (United States)'), ('18', 'English (United Kingdom)'), ('2', 'French'),
             ('22', 'French (Canada)'), ('4', 'German'), ('5', 'Italian'), ('3', 'Spanish'),
             ('20', 'Spanish (Latin America)'), ('7', 'Portuguese'), ('17', 'Portuguese (Brazil)'),
             ('6', 'Dutch'), ('8', 'Russian'), ('16', 'Polish'), ('19', 'Turkish'), ('21', 'Arabic'),
             ('0', 'Japanese'), ('9', 'Korean'), ('11', 'Chinese (Simplified)'), ('10', 'Chinese (Traditional)'),
             ('12', 'Finnish'), ('13', 'Swedish'), ('14', 'Danish'), ('15', 'Norwegian')]
PRESENT_MODES = [('Mailbox', 'Mailbox (low latency, no tearing)'), ('Fifo', 'FIFO (VSync)'),
                 ('FifoRelaxed', 'FIFO Relaxed'), ('Immediate', 'Immediate (tearing)')]
# The games render 1920x1080; the window (or the screen in fullscreen) gets that image scaled
# to its size: FSR 1 (EASU) or bilinear, then RCAS sharpening (BB_RCAS_ATTENUATION, lower
# is sharper).
WINDOW_SIZES = [('1280x720', '1280 × 720'), ('1600x900', '1600 × 900'),
                ('1920x1080', "1920 × 1080 (the games' own)"), ('2560x1440', '2560 × 1440'),
                ('1680x1050', '1680 × 1050 (16:10)'), ('1920x1200', '1920 × 1200 (16:10)'), ('2560x1600', '2560 × 1600 (16:10)'),
                ('3840x2160', '3840 × 2160 (4K)'), ('2560x1080', '2560 × 1080 (21:9)'),
                ('3440x1440', '3440 × 1440 (21:9)'), ('3840x1600', '3840 × 1600 (21:9)'),
                ('5120x1440', '5120 × 1440 (32:9)')]
SCALERS = [('fsr1', 'FSR 1 (AMD FidelityFX, sharp)'), ('bilinear', 'Smooth (bilinear)')]
# Anisotropic filtering of scene textures (BB_ANISO; 0 = the game's own).
ANISOTROPY = [('0', "Off (the game's own)"), ('4', '4x'), ('8', '8x'), ('16', '16x')]
SHARPENING = [('off', 'Off'), ('1000', 'Low'), ('500', 'Medium'), ('250', 'High'), ('0', 'Maximum')]
LOW_LATENCY = [('0', 'Off'), ('1', 'On'), ('2', 'On + boost (NVIDIA: GPU clocks stay up)')]
# The speaker layout the games are told (BB_SPEAKERS; from drakolordx7's upstream change, PR #392).
SPEAKERS = [('auto', 'Automatic (the Windows speaker setup)'), ('2', 'Stereo'), ('6', '5.1 surround'),
            ('8', '7.1 surround')]
# Controls (input.ini, read by the game: src/runtime_pad.c). Actions with their PS4 names, the
# default keys ("A|B": two bindings) and the default controller buttons (SDL names).
BUTTON_ACTIONS = [
    ('cross', 'Cross ✕', 'Space', 'a'), ('circle', 'Circle ○', 'C', 'b'),
    ('square', 'Square □', 'F', 'x'), ('triangle', 'Triangle △', 'E', 'y'),
    ('l1', 'L1', 'Q', 'leftshoulder'), ('r1', 'R1', 'G', 'rightshoulder'),
    ('l2', 'L2 (aim)', 'Mouse Right', 'lefttrigger'), ('r2', 'R2 (fire)', 'Mouse Left', 'righttrigger'),
    ('l3', 'L3', 'Left Shift', 'leftstick'), ('r3', 'R3', 'V', 'rightstick'),
    ('options', 'Options', 'Escape|Return', 'start'), ('touchpad', 'Touchpad', 'Tab', 'back'),
    ('up', 'D-pad up', 'Up', 'dpup'), ('down', 'D-pad down', 'Down', 'dpdown'),
    ('left', 'D-pad left', 'Left|Wheel Up', 'dpleft'), ('right', 'D-pad right', 'Right|Wheel Down', 'dpright'),
]
STICK_ACTIONS = [
    ('ls_up', 'Move forward', 'W'), ('ls_down', 'Move back', 'S'),
    ('ls_left', 'Move left', 'A'), ('ls_right', 'Move right', 'D'),
    ('rs_up', 'Look up', 'I'), ('rs_down', 'Look down', 'K'),
    ('rs_left', 'Look left', 'J'), ('rs_right', 'Look right', 'L'),
    ('rotate_ccw', 'Turn valve / wheel counter-clockwise (hold)', 'R'),
    ('rotate_cw', 'Turn valve / wheel clockwise (hold)', 'T'),
    ('walk', 'Walk (hold with the movement keys)', 'Left Ctrl'),
]
# Hold a rotate key and the left stick circles (what a stick turned in circles asks for), which the
# eight movement-key directions cannot do. Walk: the movement keys push the
# stick part way (walk_speed). Both by drakolordx7, from his fork (46aec0d3, 6455d6bb).
# Keys added after players already had their own bindings: the default is left out where the player
# already uses that key for something else.
LATE_ACTIONS = ('rotate_ccw', 'rotate_cw', 'walk')
WALK_SPEED_MIN, WALK_SPEED_MAX = 50, 100
DEFAULT_KEYS = {a: k for a, _t, k, _p in BUTTON_ACTIONS} | {a: k for a, _t, k in STICK_ACTIONS}
DEFAULT_PAD = {a: p for a, _t, _k, p in BUTTON_ACTIONS}
PAD_BUTTONS = [('a', 'A / Cross'), ('b', 'B / Circle'), ('x', 'X / Square'), ('y', 'Y / Triangle'),
               ('leftshoulder', 'LB / L1'), ('rightshoulder', 'RB / R1'),
               ('lefttrigger', 'LT / L2'), ('righttrigger', 'RT / R2'),
               ('leftstick', 'Left stick click / L3'), ('rightstick', 'Right stick click / R3'),
               ('start', 'Start / Options'), ('back', 'Back / Share'), ('touchpad', 'Touchpad click'),
               ('dpup', 'D-pad up'), ('dpdown', 'D-pad down'), ('dpleft', 'D-pad left'),
               ('dpright', 'D-pad right'), ('misc1', 'Share / Mic (misc)'), ('paddle1', 'Paddle 1'),
               ('paddle2', 'Paddle 2'), ('paddle3', 'Paddle 3'), ('paddle4', 'Paddle 4'),
               ('none', 'Not assigned')]
MOUSE_SENSITIVITY = [('0.25', '0.25'), ('0.5', '0.5'), ('0.75', '0.75'), ('1.0', '1.0 (default)'),
                     ('1.25', '1.25'), ('1.5', '1.5'), ('2.0', '2.0'), ('2.5', '2.5'), ('3.0', '3.0'),
                     ('4.0', '4.0')]
# Tk key names → SDL key names (letters and digits map to themselves, upper case).
TK_KEYS = {'space': 'Space', 'Return': 'Return', 'Escape': 'Escape', 'Tab': 'Tab', 'BackSpace': 'Backspace',
           'Shift_L': 'Left Shift', 'Shift_R': 'Right Shift', 'Control_L': 'Left Ctrl',
           'Control_R': 'Right Ctrl', 'Alt_R': 'Right Alt', 'Caps_Lock': 'CapsLock', 'Up': 'Up',
           'Down': 'Down', 'Left': 'Left', 'Right': 'Right', 'Delete': 'Delete', 'Home': 'Home',
           'End': 'End', 'Prior': 'PageUp', 'Next': 'PageDown', 'minus': '-', 'equal': '=',
           'Menu': 'Application', '[': '[', ']': ']', 'bracketleft': '[', 'bracketright': ']',
           'semicolon': ';', 'apostrophe': "'", 'comma': ',', 'period': '.', 'slash': '/', 'backslash': '\\', 'grave': '`', 'KP_Enter': 'Keypad Enter',
           'KP_Add': 'Keypad +', 'KP_Subtract': 'Keypad -', 'KP_Multiply': 'Keypad *',
           'KP_Divide': 'Keypad /', 'KP_Decimal': 'Keypad .', 'KP_Delete': 'Keypad .',
           'KP_Insert': 'Keypad 0', 'KP_End': 'Keypad 1', 'KP_Down': 'Keypad 2', 'KP_Next': 'Keypad 3',
           'KP_Left': 'Keypad 4', 'KP_Begin': 'Keypad 5', 'KP_Right': 'Keypad 6', 'KP_Home': 'Keypad 7',
           'KP_Up': 'Keypad 8', 'KP_Prior': 'Keypad 9'}
# Tk on Windows names numpad keys like the main ones ("8", "plus"), only the keycode tells them apart (#224).
WIN_NUMPAD = {**{0x60 + n: f'Keypad {n}' for n in range(10)},
              0x6A: 'Keypad *', 0x6B: 'Keypad +', 0x6D: 'Keypad -', 0x6E: 'Keypad .', 0x6F: 'Keypad /'}
MOUSE_SENS_MIN, MOUSE_SENS_MAX = 0.1, 10.0  # the Controls page slider (default 2.8)
# Times the sensitivity while aiming, and for up and down (1 = the same as looking / sideways).
MOUSE_RATIO_MIN, MOUSE_RATIO_MAX = 0.25, 4.0
# Insert opens the in-game settings menu; Left Alt frees the mouse cursor.
RESERVED_KEYS = {'Insert': 'Insert opens the in-game settings menu.',
                 'Alt_L': 'Left Alt frees the mouse cursor while held.'}

APP_DEFAULTS = {'game_dir': '', 'user_dir': '', 'portable': False, 'language': '1', 'ui_language': '', 'player_name': '',
                'fullscreen': False, 'pause_in_background': False, 'present_mode': 'Mailbox',
                'show_fps': False,
                'offline_player_id': True, 'anisotropy': '0',
                'window_size': '1920x1080', 'scaler': 'fsr1', 'sharpening': '500', 'low_latency': '0',
                'speakers': 'auto', 'extra_env': '', 'close_on_play': False,
                'mouse_look': True, 'mouse_sensitivity': '2.8', 'mouse_invert_y': False,
                'mouse_aim_sensitivity': '0.6', 'mouse_vertical': '1.0',
                'pad_invert_y': False, 'pad_background': False, 'pad_vibration': True, 'pad_vibration_strength': '100',
                'walk_speed': '65', 'key_bindings': {}, 'pad_bindings': {}, 'check_updates': True,
                'notes_hide_after_update': False}


# Advanced > Reset all settings keeps where things are and who plays: the game and saves folders, the
# console and launcher languages and the player name. Everything else in APP_DEFAULTS (display, controls,
# game options, advanced) goes back.
RESET_KEEP = {'game_dir', 'user_dir', 'language', 'ui_language', 'player_name', 'notes_hide_after_update'}
# Options of the base port that do nothing for this game, dropped from saved settings: the game runs a fixed
# 30 FPS step (a higher rate speeds it up), and the anti-aliasing, frame generation and render resolution work
# only on the scenes and resolution patches of the games the base port was made for (this game's scene is never
# found). HDR output was never tested on this game: the game always starts in SDR.
OBSOLETE_KEYS = ('frame_rate', 'fps_limit', 'render_resolution', 'anti_aliasing', 'dlss_model', 'aa_sharpness',
                 'frame_generation', 'frame_gen_multiplier', 'hdr', 'hdr_paper_white',
                 'hdr_peak_nits')


def reset_settings(s):
    """The settings s with every option outside RESET_KEEP back to its default (keys the launcher keeps
    for itself, outside APP_DEFAULTS, are left alone)."""
    return {**s, **{key: copy.deepcopy(value) for key, value in APP_DEFAULTS.items() if key not in RESET_KEEP}}


UI_LANGUAGE = 'en'


def _(text):
    """Translate launcher text, keeping English as the fallback."""
    return port_i18n.translate(UI_LANGUAGE, text)


# ---------------------------------------------------------------------------------------------
# Command line roles of the frozen executable.

def attach_stdio():
    """A windowed executable starts without sys.stdout; inherited pipes or a console still exist."""
    import msvcrt
    for name, std in (('stdout', -11), ('stderr', -12)):
        if getattr(sys, name) is not None:
            continue
        stream = None
        handle = ctypes.windll.kernel32.GetStdHandle(std)
        if handle and handle != ctypes.c_void_p(-1).value:
            try:
                stream = open(msvcrt.open_osfhandle(handle, os.O_WRONLY), 'w', encoding='utf-8',
                              errors='replace', buffering=1)
            except OSError:
                stream = None
        setattr(sys, name, stream or open(os.devnull, 'w'))


def run_role(argv):
    """--run [args]: run.py; --script <file> [args]: a preparation script. Returns an exit code."""
    attach_stdio()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True, errors='replace', **({} if stream.isatty() else {'encoding': 'utf-8'}))
        except (AttributeError, ValueError):
            pass
    if argv[0] == '--script':
        path, sys.argv = argv[1], argv[1:]
    else:
        path = str(PORT_DIR / 'run.py')
        sys.argv = [path, *argv[1:]]
    try:
        runpy.run_path(path, run_name='__main__')
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
    return 0


def run_command():
    return [sys.executable, '--run'] if FROZEN else [sys.executable, str(PORT_DIR / 'run.py')]


# ---------------------------------------------------------------------------------------------
# Settings.

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def ini_path():
    return Path(os.environ.get('BB_CONFIG', DATA_DIR / 'bbport.ini'))


def write_atomic(path, text):
    """Writes a whole file through a temporary file and a rename, so a crash or power loss mid-write leaves
    the old file, never an empty or half-written one (poncho-ajmv's #605)."""
    path = Path(path)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:  # same newlines as the write_text it replaces
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):  # another program reading the file can briefly block the rename on Windows
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


def set_ini(key, value):
    """bbport.ini (read by the game; the in-game menu edits it): one key rewritten in place."""
    path = ini_path()
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        lines = []
    out, found = [], False
    for line in lines:
        if '=' in line and not line.lstrip().startswith('#') and line.split('=', 1)[0].strip() == key:
            out.append(f'{key}={value}')
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f'{key}={value}')
    write_atomic(path, '\n'.join(out) + '\n')


def game_info(folder):
    """{'title', 'id', 'version'} of a game folder (sce_sys/param.sfo), or None without the game's executable."""
    folder = Path(folder or '.')
    if not (folder / GAME_EXE).is_file():
        return None
    info = {'title': 'Game', 'id': folder.name, 'version': '?'}
    try:
        from prepare import sfo
        values = sfo((folder / 'sce_sys/param.sfo').read_bytes())
        # The newer of APP_VER and VERSION: a package with an update built in can keep APP_VER 01.00.
        versions = [v for v in (values.get('APP_VER'), values.get('VERSION')) if v]
        info.update(title=values.get('TITLE', info['title']).replace('™', '').strip(),
                    id=values.get('TITLE_ID', info['id']),
                    version=max(versions, key=lambda v: tuple(int(p) for p in v.split('.') if p.isdigit()))
                    if versions else '?')
    except (OSError, ValueError, ImportError):
        pass
    return info


CLEARED_CACHE = 'cache.cleared-'  # user/cache renamed by Clear shader cache, waiting to be deleted


def delete_cleared_caches():
    """Deletes the caches set aside by Clear shader cache (also ones a closed launcher left half deleted)."""
    for folder in (DATA_DIR / 'user').glob(f'{CLEARED_CACHE}*'):
        shutil.rmtree(folder, ignore_errors=True)


def game_folder(s):
    """The game folder (Game page: the one setting, the folder with eboot.bin)."""
    return str(s.get('game_dir') or '').strip()


def game_available(s):
    """The game's executable is in the game folder."""
    folder = game_folder(s)
    return bool(folder) and (Path(folder) / GAME_EXE).is_file()


def mouse_sensitivity(s):
    """The saved sensitivity as the game reads it: a number in the slider's range."""
    try:
        return f"{min(MOUSE_SENS_MAX, max(MOUSE_SENS_MIN, float(s.get('mouse_sensitivity')))):.2f}"
    except (TypeError, ValueError):
        return '2.80'


def mouse_ratio(s, key, top=MOUSE_RATIO_MAX):
    """A saved multiplier of the sensitivity (aiming, vertical) as the game reads it: in the slider's range."""
    try:
        return f"{min(top, max(MOUSE_RATIO_MIN, float(s.get(key)))):.2f}"
    except (TypeError, ValueError):
        return f"{float(APP_DEFAULTS.get(key, '1.0')):.2f}"


def vibration_strength(s):
    """Saved vibration percentage, clamped at the launcher/runtime boundary."""
    try:
        return min(100, max(0, int(float(s.get('pad_vibration_strength', 100)))))
    except (TypeError, ValueError):
        return 100


def walk_speed(s):
    """How far the walk key lets the movement keys push the stick (percent, input.ini walk_speed)."""
    try:
        return min(WALK_SPEED_MAX, max(WALK_SPEED_MIN, int(float(s.get('walk_speed', 65)))))
    except (TypeError, ValueError):
        return 65


def controller_probe_path():
    """The packaged or development loader, which also provides the lightweight controller probe."""
    configured = os.environ.get('BB_PROBE')
    candidates = ([Path(configured)] if configured else []) + [PORT_DIR / 'bin' / 'bb-probe.exe',
                                                               PORT_DIR / 'out' / 'bb-probe.exe']
    return next((path for path in candidates if path.is_file()), None)


def controller_probe_environment(probe):
    """Development builds find SDL beside MSYS2; packages already keep it beside bb-probe."""
    env = dict(os.environ)
    if not (probe.parent / 'SDL3.dll').is_file():
        clang64 = Path(env.get('MSYS2_ROOT', r'C:\msys64')) / 'clang64' / 'bin'
        if clang64.is_dir():
            env['PATH'] = f'{clang64}{os.pathsep}{env.get("PATH", "")}'
    return env


def parse_controller_probe(text):
    """Parse bb-probe's deliberately small key=value controller response."""
    values = {}
    for line in text.splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip()
    return {'connected': values.get('connected') == '1',
            'name': values.get('name', ''),
            'rumble': values.get('rumble') == '1',
            'tested': values.get('tested') == '1'}


def side_buttons():
    """(Mouse 4, Mouse 5) held right now: the system's XBUTTON1 / XBUTTON2 (virtual keys 5 and 6)."""
    try:
        return tuple(bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000) for vk in (5, 6))
    except (AttributeError, OSError):
        return (False, False)


def input_ini_path():
    return Path(os.environ.get('BB_INPUT_CONFIG', DATA_DIR / 'input.ini'))


def key_bindings(s):
    """Every action's keys ("A|B"): the player's own, else the defaults; a late action's default key that
    the player already gave to something else stays theirs (the late action is left unbound)."""
    saved = s.get('key_bindings') or {}
    keys = {**DEFAULT_KEYS, **saved}
    taken = {k.strip() for a, v in keys.items() if a not in LATE_ACTIONS or a in saved for k in v.split('|')}
    for action in LATE_ACTIONS:
        if action not in saved and DEFAULT_KEYS[action] in taken:
            keys[action] = ''
    return keys


# The first line of input.ini when the game's in-game menu wrote it (its Controls page, gpu/shim/bbport_overlay.cpp).
GAME_CONTROLS_HEADER = "# Game controls (written by the game's in-game menu, Controls page)"
GAME_CONTROLS_VALUES = ('mouse_sensitivity', 'mouse_aim_sensitivity', 'mouse_vertical', 'walk_speed')


def import_game_controls(s):
    """The in-game menu's Controls page writes input.ini itself (keys, mouse settings): those settings are taken into the
    launcher's, so that the next write_input_ini keeps them. Returns the settings taken ([] when the launcher wrote the
    file last)."""
    try:
        lines = input_ini_path().read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    if not lines or lines[0].strip() != GAME_CONTROLS_HEADER:
        return []
    keys = dict(s.get('key_bindings') or {})
    taken = []
    for line in lines[1:]:
        key, sep, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if not sep:
            continue
        if key.startswith('key.') and key[4:] in DEFAULT_KEYS:
            if value == DEFAULT_KEYS[key[4:]]:
                keys.pop(key[4:], None)
            else:
                keys[key[4:]] = value
        elif key in ('mouse_look', 'mouse_invert_y'):
            s[key] = value == '1'
            taken.append(key)
        elif key in GAME_CONTROLS_VALUES:
            s[key] = value
            taken.append(key)
    s['key_bindings'] = keys
    return taken + ['key_bindings']


def write_input_ini(s):
    """input.ini: the keyboard, mouse and controller bindings the game reads at start."""
    keys = key_bindings(s)
    pad = {**DEFAULT_PAD, **(s.get('pad_bindings') or {})}
    lines = ['# Game controls (written by the launcher, Controls page)',
             f"mouse_look={1 if s.get('mouse_look', True) else 0}",
             f"mouse_sensitivity={mouse_sensitivity(s)}",
             f"mouse_aim_sensitivity={mouse_ratio(s, 'mouse_aim_sensitivity')}",
             f"mouse_vertical={mouse_ratio(s, 'mouse_vertical')}",
             f"mouse_invert_y={1 if s.get('mouse_invert_y') else 0}",
             f"pad_invert_y={1 if s.get('pad_invert_y') else 0}",
             f"pad_vibration={1 if s.get('pad_vibration', True) else 0}",
             f"pad_vibration_strength={vibration_strength(s)}",
             f"walk_speed={walk_speed(s)}"]
    lines += [f'key.{action}={keys.get(action, "")}' for action in DEFAULT_KEYS]
    lines += [f'pad.{action}={pad.get(action, "none")}' for action in DEFAULT_PAD]
    path = input_ini_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, '\n'.join(lines) + '\n')
    return path


def game_environment(s):
    env = dict(os.environ)
    try:
        import_game_controls(s)   # (the in-game menu changed them since: kept)
        env['BB_INPUT_CONFIG'] = str(write_input_ini(s))
    except OSError:
        pass
    env['BB_GAME_DIR'] = game_folder(s)
    env['BB_EXE'] = GAME_EXE
    if s['user_dir']:
        env['BB_USER_DIR'] = s['user_dir']
    env['BB_LANGUAGE'] = s['language']
    if str(s['player_name']).strip():
        env['BB_USER_NAME'] = str(s['player_name']).strip()
    env['BB_FULLSCREEN'] = '1' if s['fullscreen'] else '0'
    # The game stands still while its window is minimized or out of focus and opens its pause menu on return
    # (an option, off by default).
    env['BB_PAUSE_ON_FOCUS_LOST'] = '1' if s.get('pause_in_background') else '0'
    env['BB_PRESENT_MODE'] = s['present_mode']
    # The game steps its logic once per frame and paces itself to every second vblank: 60 Hz gives its 30 FPS,
    # a faster vblank speeds the game up. No frame limit (the game's own pacing is the limit).
    env['BB_VBLANK_HZ'] = '60'
    env['BB_WINDOW_SIZE'] = str(s.get('window_size') or '1920x1080')
    # SDR output: HDR10 was never tested on this game (also over an older setting that turned it on).
    env['BB_HDR'] = '0'
    # A local NP ID / online ID instead of "signed out" (runtime_services.c); nothing goes online.
    if s.get('offline_player_id', True):
        env['BB_OFFLINE_NPID'] = '1'
    env['BB_ANISO'] = str(s.get('anisotropy') or '0')
    env['BB_FSR1'] = '1' if s.get('scaler', 'fsr1') == 'fsr1' else '0'
    sharpening = str(s.get('sharpening') or 'off')
    env['BB_RCAS'] = '0' if sharpening == 'off' else '1'
    if sharpening != 'off':
        env['BB_RCAS_ATTENUATION'] = sharpening
    # The temporal anti-aliasing / upscalers and frame generation never find this game's scene: off, also over
    # an older bbport.ini that turned them on (they would only make their resources and motion data for nothing).
    env['BB_UPSCALER'] = 'off'
    env['BB_FRAME_GEN'] = 'off'
    env['BB_LOW_LATENCY'] = str(s.get('low_latency') or '0')
    if str(s.get('speakers') or 'auto') != 'auto':
        env['BB_SPEAKERS'] = str(s['speakers'])
    # The controller also while another window is in front (runtime_pad.c; keyboard and mouse never).
    if s.get('pad_background', False):
        env['BB_PAD_BACKGROUND'] = '1'
    # The in-game menu (Insert) speaks the launcher's language.
    env['BB_UI_LANGUAGE'] = port_i18n.language_code(str(s.get('ui_language') or ''))
    for item in str(s['extra_env']).split():
        if '=' in item:
            key, value = item.split('=', 1)
            env[key] = value
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'  # open() and the pipes must not fall back to the ANSI code page (GBK, ...)
    return env


# ---------------------------------------------------------------------------------------------
# Look: bold manga colours. Every colour of the launcher is here, so the palette is changed in one place.
# Body text keeps at least WCAG AA contrast (4.5:1) on every background it is drawn on.

THEME = {
    'bg': '#140a1d',            # sidebar and windows (the darkest)
    'panel': '#1a0f24',         # the bottom bar with Play
    'surface': '#1f1230',       # the page
    'card': '#2a1640',          # cards
    'card_hi': '#38204f',       # fields, lists, key boxes
    'line': '#5a3a80',          # borders
    'shadow': '#0e0614',        # the cards' hard shadow
    'text': '#f3eefa',          # body text (14:1 on card)
    'muted': '#a79bbd',         # secondary text (6:1 on card)
    'faint': '#8f82a6',         # the version line (4.6:1 on bg)
    'accent': '#e0368c',        # magenta-pink: active and hover, Play, switches
    'accent_hi': '#ec4e9c',     # the accent under the mouse
    'on_accent': '#ffffff',     # text on the accent (5:1)
    'highlight': '#f2c230',     # gold: headings, the selected page, highlights
    'highlight_hi': '#f7d35e',
    'highlight_dim': '#b8901f',
    'nav_active': '#2a1640',    # the selected page in the sidebar
    'nav_hover': '#24143a',
    'track': '#3d2757',         # switch and slider tracks, disabled buttons
    'knob': '#a79bbd',
    'knob_on': '#f3eefa',
    'button': '#33204b',
    'button_hi': '#43295f',
    'button_line': '#6b4796',   # the border of the ordinary buttons
    'check_off': '#7a6699',     # an unchecked box's border
    'scrollbar': '#3d2757',
    'scrollbar_hi': '#5a3a80',
    'log_text': '#e6dcf3',
    'error': '#ff7a6b',
    'banner': '#2a1640',        # the Play page banner
    'banner_lines': '#33194d',  # its speed lines
}
BG, PANEL, SURFACE, CARD, LINE = THEME['bg'], THEME['panel'], THEME['surface'], THEME['card'], THEME['line']
TEXT, MUTED, CARD_HI = THEME['text'], THEME['muted'], THEME['card_hi']
ACCENT, ACCENT_HI = THEME['accent'], THEME['accent_hi']
HIGHLIGHT, HIGHLIGHT_HI, HIGHLIGHT_DIM = THEME['highlight'], THEME['highlight_hi'], THEME['highlight_dim']
# The widgets' colours (port_widgets.py).
COLORS = {key: THEME[key] for key in ('surface', 'card', 'card_hi', 'line', 'text', 'muted', 'accent', 'accent_hi',
                                      'on_accent', 'highlight', 'track', 'knob', 'knob_on', 'button', 'button_hi',
                                      'button_line', 'shadow')}
# Sidebar icons (Segoe Fluent Icons on Windows 11, Segoe MDL2 Assets on Windows 10).
NAV_ICONS = {'play': '\ue768', 'game': '\ue7fc', 'display': '\ue7f4', 'controls': '\ue765',
             'trophies': '\ue734', 'advanced': '\ue713', 'log': '\ue8a5'}
# Trophy grades as the console colours them (the platinum cool white-blue, the rest metal).
TROPHY_COLORS = {'P': '#9fd0f5', 'G': THEME['highlight'], 'S': '#cfd3da', 'B': '#cf8548'}


def load_settings():
    """The saved settings over the defaults."""
    saved = load_json(CONFIG_FILE, {})
    settings = {key: value for key, value in {**APP_DEFAULTS, **saved}.items() if key not in OBSOLETE_KEYS}
    settings['portable'] = CONFIG_FILE == PORTABLE_FILE
    if import_game_controls(settings):   # the in-game menu's Controls page changed them in the last game
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            write_atomic(CONFIG_FILE, json.dumps(settings, indent=2) + '\n')
            write_input_ini(settings)   # (the launcher's again: the change is in its settings now)
        except OSError:
            pass
    return settings


class Launcher:
    def __init__(self, root, tk, ttk, filedialog, messagebox):
        global UI_LANGUAGE
        self.tk, self.ttk, self.filedialog, self.messagebox = tk, ttk, filedialog, messagebox
        self.root = root
        self.app = load_settings()
        UI_LANGUAGE = port_i18n.language_code(self.app.get('ui_language', ''))
        self.vars = {}
        self.process = self.job = None
        self.entered, self.last_problem, self.stopping = False, '', False
        self.output = queue.Queue()
        self.ui_calls = queue.Queue()
        self.info = None
        self.update_box = None
        self.update_offer = self.update_text = None  # shown again after a language change
        self.updating = False
        self.reader = None
        self.closed = False
        root.title(f'{NAME} {VERSION} — PS4 game port for Windows')
        root.configure(bg=BG)
        self.dpi = root.winfo_fpixels('1i') / 96.0
        root.geometry(f'{self.px(1180)}x{self.px(860)}')
        root.minsize(self.px(1040), self.px(760))
        self.set_icon()
        self.load_fonts()
        self.style()
        self.build()
        self.show('play')
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(100, self.drain_output)
        root.after(150, self.detect_controller)
        # This version's release notes, once (the first start after an update).
        if self.app.get('notes_seen') != VERSION and not self.app.get('notes_hide_after_update'):
            root.after(900, self.show_new_notes)
        threading.Thread(target=delete_cleared_caches, daemon=True).start()
        if UPDATES and self.app.get('check_updates', True):
            threading.Thread(target=self.check_update, daemon=True).start()

    def px(self, size):
        return int(size * self.dpi)

    def set_icon(self):
        try:
            self.root.iconbitmap(default=str(PORT_DIR / 'launcher' / 'port.ico'))
        except self.tk.TclError:
            pass

    def load_fonts(self):
        """Segoe UI throughout; Segoe UI Black (Windows 10 and 11) for the bold headings."""
        import tkinter.font as tkfont
        families = set(tkfont.families(self.root))
        self.brand_family = 'Segoe UI Black' if 'Segoe UI Black' in families else 'Segoe UI'
        self.font_hero = (self.brand_family, 28, 'bold')
        self.font_brand_xl = (self.brand_family, 24, 'bold')
        self.font_brand_lg = (self.brand_family, 18, 'bold')
        self.font_brand_md = (self.brand_family, 13, 'bold')
        self.font_brand_sm = (self.brand_family, 10)
        self.font_ui = ('Segoe UI', 10)
        self.font_ui_sm = ('Segoe UI', 9)
        self.font_ui_md = ('Segoe UI Semibold', 10)
        self.font_button = ('Segoe UI Semibold', 10)
        self.font_play = ('Segoe UI Semibold', 13)
        self.font_title = (self.brand_family, 22, 'bold')
        self.font_card = (self.brand_family, 9, 'bold')
        icons = next((f for f in ('Segoe Fluent Icons', 'Segoe MDL2 Assets') if f in families), None)
        self.font_icon = (icons, 13) if icons else None
        self.font_icon_sm = (icons, 11) if icons else None

    # ---- look --------------------------------------------------------------------------------
    def check_images(self):
        """16 px (DPI-scaled) check box images: the clam theme draws a cross."""
        tk = self.tk
        n = max(14, int(16 * self.dpi))
        images = []
        for checked in (False, True):
            image = tk.PhotoImage(width=n + self.px(8), height=n)
            border = max(2, round(n / 8))
            image.put(ACCENT if checked else THEME['check_off'], to=(0, 0, n, n))
            image.put(ACCENT if checked else CARD, to=(border, border, n - border, n - border))
            if checked:
                x0, y0, x1, y1, x2, y2 = .22 * n, .52 * n, .42 * n, .72 * n, .78 * n, .28 * n
                width = max(1, round(n / 9))
                for t in range(40):
                    f = t / 39
                    for x, y in ((x0 + (x1 - x0) * f, y0 + (y1 - y0) * f), (x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)):
                        image.put(THEME['on_accent'], to=(int(x), int(y), int(x) + width, int(y) + width))
            images.append(image)
        self.check_off, self.check_on = images

    def style(self):
        s = self.ttk.Style(self.root)
        s.theme_use('clam')
        self.check_images()
        s.element_create('Nd.indicator', 'image', self.check_off, ('selected', self.check_on), sticky='')
        s.layout('TCheckbutton', [('Checkbutton.padding', {'sticky': 'nswe', 'children': [
            ('Nd.indicator', {'side': 'left', 'sticky': ''}),
            ('Checkbutton.focus', {'side': 'left', 'sticky': 'w', 'children': [
                ('Checkbutton.label', {'sticky': 'nswe'})]})]})])
        base = self.font_ui
        self.root.option_add('*TCombobox*Listbox.background', CARD)
        self.root.option_add('*TCombobox*Listbox.foreground', TEXT)
        self.root.option_add('*TCombobox*Listbox.selectBackground', ACCENT)
        self.root.option_add('*TCombobox*Listbox.font', base)
        s.configure('.', background=SURFACE, foreground=TEXT, fieldbackground=CARD, bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, troughcolor=CARD, focuscolor=HIGHLIGHT, font=base)
        s.configure('TFrame', background=SURFACE)
        s.configure('Shell.TFrame', background=SURFACE)
        s.configure('Card.TFrame', background=CARD)
        s.configure('TLabel', background=CARD, foreground=TEXT)
        s.configure('Shell.TLabel', background=SURFACE, foreground=TEXT)
        s.configure('Muted.TLabel', background=CARD, foreground=MUTED, font=('Segoe UI', 9))
        s.configure('Warn.TLabel', background=CARD, foreground=HIGHLIGHT, font=('Segoe UI', 9))
        s.configure('ShellMuted.TLabel', background=SURFACE, foreground=MUTED, font=('Segoe UI', 9))
        s.configure('Section.TLabel', background=SURFACE, foreground=HIGHLIGHT,
                    font=(self.brand_family, 10, 'bold'))
        s.configure('TCheckbutton', background=SURFACE, foreground=TEXT, padding=(0, 3))
        s.map('TCheckbutton', background=[('active', SURFACE)], foreground=[('disabled', MUTED)])
        s.configure('Ghost.TButton', background=CARD, foreground=MUTED, padding=(16, 8), borderwidth=0)
        s.map('Ghost.TButton', background=[('active', CARD)], foreground=[('active', TEXT)])
        s.configure('TCombobox', arrowcolor=ACCENT, foreground=TEXT, padding=(8, 5), bordercolor=CARD_HI,
                    lightcolor=CARD_HI, darkcolor=CARD_HI, background=CARD_HI, arrowsize=14)
        s.map('TCombobox', fieldbackground=[('readonly', CARD_HI)], foreground=[('readonly', TEXT)],
              selectbackground=[('readonly', CARD_HI)], selectforeground=[('readonly', TEXT)],
              bordercolor=[('focus', ACCENT)], lightcolor=[('focus', ACCENT)], background=[('active', THEME['button_hi'])])
        s.configure('TEntry', foreground=TEXT, insertcolor=TEXT, padding=(8, 5), fieldbackground=CARD_HI,
                    bordercolor=CARD_HI, lightcolor=CARD_HI, darkcolor=CARD_HI)
        s.map('TEntry', bordercolor=[('focus', ACCENT)], lightcolor=[('focus', ACCENT)])
        s.configure('TButton', background=THEME['button'], foreground=TEXT, padding=(14, 7), borderwidth=0)
        s.map('TButton', background=[('active', THEME['button_hi']), ('disabled', PANEL)], foreground=[('disabled', MUTED)])
        s.configure('Vertical.TScrollbar', background=THEME['scrollbar'], arrowcolor=MUTED, troughcolor=SURFACE,
                    bordercolor=SURFACE, lightcolor=THEME['scrollbar'], darkcolor=THEME['scrollbar'], gripcount=0,
                    arrowsize=12)
        s.map('Vertical.TScrollbar', background=[('active', THEME['scrollbar_hi'])])

    # ---- widget helpers ----------------------------------------------------------------------
    def var(self, key):
        if key not in self.vars:
            value = self.app.get(key, APP_DEFAULTS[key])
            v = self.tk.BooleanVar(value=bool(value)) if isinstance(APP_DEFAULTS[key], bool) \
                else self.tk.StringVar(value=str(value))
            self.vars[key] = v
        return self.vars[key]

    def choice(self, parent, key, options, width=36, on_change=None):
        var = self.var(key)
        values = [v for v, _t in options]
        box = self.ttk.Combobox(parent, values=[_(t) for _v, t in options], state='readonly', width=width)
        if var.get() not in values:
            var.set(values[0])

        def show(*_args):
            box.current(values.index(var.get()) if var.get() in values else 0)
        show()
        def selected(_event):
            var.set(values[box.current()])
            if on_change:
                on_change()
        box.bind('<<ComboboxSelected>>', selected)
        var.trace_add('write', show)

        def set_options(new_options):
            values[:] = [v for v, _t in new_options]
            box.configure(values=[_(t) for _v, t in new_options])
            show()
        box.set_options = set_options
        return box

    def next_row(self, parent):
        return parent.grid_size()[1]

    def target(self, parent):
        """Where a page's rows go: its current card (one is opened when rows come before a section)."""
        if parent in self.page_cards:
            if self.page_cards[parent] is None:
                self.new_card(parent, None)
            self.page_cards[parent].refit()
            return self.page_cards[parent].inner
        return parent

    def new_card(self, page, title):
        from port_widgets import Card
        card = Card(self.tk, page, COLORS, self.px, title, self.font_card)
        card.canvas.grid(row=self.next_row(page), column=0, columnspan=2, sticky='ew', pady=(0, self.px(14)))
        self.page_cards[page] = card
        return card

    def toggle(self, parent, variable, background=CARD):
        from port_widgets import Toggle
        return Toggle(self.tk, parent, variable, COLORS, self.px, background)

    def pill(self, parent, text, command, kind='secondary', background=CARD, padding=(16, 8), icon=None):
        from port_widgets import PillButton
        return PillButton(self.tk, parent, text, command, COLORS, self.px,
                          self.font_play if kind == 'primary' and icon else self.font_button, kind,
                          background, padding, icon, self.font_icon_sm)

    def row(self, parent, title, widget, hint=None):
        parent = self.target(parent)
        r = self.next_row(parent)
        self.ttk.Label(parent, text=title).grid(row=r, column=0, sticky='nw', padx=(0, 24), pady=(9, 0))
        widget.grid(row=r, column=1, sticky='w', pady=(5, 0), in_=parent)
        widget.lift()
        if hint:
            self.ttk.Label(parent, text=hint, style='Muted.TLabel', wraplength=self.px(560), justify='left').grid(
                row=r + 1, column=1, sticky='w', pady=(3, 4))
        return widget

    def check(self, parent, key, title, hint=None, indent=0):
        parent = self.target(parent)
        r = self.next_row(parent)
        line = self.tk.Frame(parent, bg=CARD)
        line.grid(row=r, column=0, columnspan=2, sticky='w', pady=(7, 0), padx=(self.px(indent), 0))
        self.toggle(line, self.var(key)).pack(side='left')
        label = self.tk.Label(line, text=title, bg=CARD, fg=TEXT, font=self.font_ui, cursor='hand2')
        label.pack(side='left', padx=(self.px(12), 0))
        label.bind('<Button-1>', lambda _e: self.var(key).set(not self.var(key).get()))
        if hint:
            self.ttk.Label(parent, text=hint, style='Muted.TLabel', wraplength=self.px(640), justify='left').grid(
                row=r + 1, column=0, columnspan=2, sticky='w', padx=(self.px(52), 0), pady=(2, 2))

    def note(self, parent, text, top=12):
        parent = self.target(parent)
        self.ttk.Label(parent, text=text, style='Muted.TLabel', wraplength=self.px(680), justify='left').grid(
            row=self.next_row(parent), column=0, columnspan=2, sticky='w', pady=(top, 0))

    def section(self, parent, title, top=18):
        if parent in self.page_cards:
            return self.new_card(parent, title).inner
        self.ttk.Label(parent, text=title, style='Section.TLabel').grid(
            row=self.next_row(parent), column=0, columnspan=2, sticky='w', pady=(top, 2))
        return parent

    def folder(self, parent, key, title, prompt, hint=None, on_change=None):
        var = self.var(key)
        holder = self.tk.Frame(self.target(parent), bg=CARD)
        self.ttk.Entry(holder, textvariable=var, width=54).pack(side='left')

        def browse():
            chosen = self.filedialog.askdirectory(title=prompt, initialdir=var.get() or str(PORT_DIR))
            if chosen:
                var.set(str(Path(chosen)))
        self.pill(holder, _('Browse…'), browse, padding=(14, 6)).pack(side='left', padx=(8, 0))
        self.pill(holder, _('Open'), lambda: self.open_path(var.get(), key), kind='ghost',
                  padding=(12, 6)).pack(side='left', padx=(4, 0))
        if on_change:
            var.trace_add('write', lambda *_a: on_change())
        return self.row(parent, title, holder, hint)

    def page(self, name, title, subtitle):
        tk = self.tk
        outer = tk.Frame(self.content, bg=SURFACE)
        shell = tk.Frame(outer, bg=SURFACE)
        shell.pack(fill='both', expand=True, padx=self.px(18), pady=(self.px(14), 0))
        head = tk.Frame(shell, bg=SURFACE)
        head.pack(fill='x', padx=self.px(26), pady=(self.px(18), self.px(14)))
        tk.Label(head, text=title, bg=SURFACE, fg=TEXT, font=self.font_title).pack(anchor='w')
        tk.Label(head, text=subtitle, bg=SURFACE, fg=MUTED, font=self.font_ui).pack(anchor='w', pady=(2, 0))
        # The page body scrolls when it is taller than the window (Display holds many options).
        body = tk.Frame(shell, bg=SURFACE)
        body.pack(fill='both', expand=True)
        canvas = tk.Canvas(body, bg=SURFACE, highlightthickness=0, bd=0)
        bar = self.ttk.Scrollbar(body, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side='left', fill='both', expand=True)
        inner = self.ttk.Frame(canvas, style='Shell.TFrame', padding=(26, 0, 26, 12))
        inner.columnconfigure(1, weight=1)
        self.page_cards[inner] = None
        window = canvas.create_window(0, 0, window=inner, anchor='nw')

        def fit(_event=None):
            canvas.itemconfigure(window, width=canvas.winfo_width())
            canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), inner.winfo_reqheight()))
            if inner.winfo_reqheight() > canvas.winfo_height():
                bar.pack(side='right', fill='y')
            else:
                bar.pack_forget()
                canvas.yview_moveto(0)
        inner.bind('<Configure>', fit)
        canvas.bind('<Configure>', fit)

        self.scrollers[name] = (canvas, bar)
        self.pages[name] = outer
        return inner

    def on_wheel(self, event):
        """The mouse wheel scrolls the page under the pointer (also over its buttons and lists;
        lists do not change their choice); while a control is being bound it is the binding."""
        if getattr(self, 'capturing', None):
            return self.captured_wheel(event)
        scroller = self.scrollers.get(self.current_page)
        if scroller:
            canvas, bar = scroller
            x, y = self.root.winfo_pointerxy()
            inside = (canvas.winfo_rootx() <= x < canvas.winfo_rootx() + canvas.winfo_width() and
                      canvas.winfo_rooty() <= y < canvas.winfo_rooty() + canvas.winfo_height())
            if inside and bar.winfo_ismapped():
                canvas.yview_scroll(-1 * (event.delta // 120), 'units')
        return 'break'

    # ---- layout ------------------------------------------------------------------------------
    def build(self):
        tk = self.tk
        side_w = self.px(248)
        side = tk.Frame(self.root, bg=BG, width=side_w)
        side.pack(side='left', fill='y')
        side.pack_propagate(False)
        tk.Label(side, text=NAME.upper(), bg=BG, fg=HIGHLIGHT, font=self.font_brand_lg, anchor='w').pack(
            anchor='w', padx=18, pady=(28, 0))
        tk.Frame(side, bg=ACCENT, height=self.px(4), width=self.px(56)).pack(anchor='w', padx=18, pady=(6, 0))
        notes = bool(release_notes(1))
        version_label = tk.Label(side, text=_('version {}').format(VERSION) + ('  \u00b7  ' + _("what's new") if notes else ''),
                                 bg=BG, fg=THEME['faint'], font=self.font_ui_sm, anchor='w',
                                 cursor='hand2' if notes else '')
        version_label.pack(anchor='w', padx=18, pady=(1, 0))
        if notes:
            version_label.bind('<Button-1>', lambda _e: self.show_notes())
            version_label.bind('<Enter>', lambda _e: version_label.configure(fg=ACCENT_HI))
            version_label.bind('<Leave>', lambda _e: version_label.configure(fg=THEME['faint']))
        tk.Frame(side, bg=LINE, height=self.px(2)).pack(fill='x', padx=18, pady=(16, 14))
        self.nav, self.nav_pills, self.nav_icons, self.nav_marks, self.current_page = {}, {}, {}, {}, None
        for name, title in (('play', _('Play')), ('game', _('Game')), ('display', _('Display')),
                            ('controls', _('Controls')), ('trophies', _('Trophies')), ('advanced', _('Advanced')),
                            ('log', _('Log'))):
            row = tk.Frame(side, bg=BG, cursor='hand2')
            row.pack(fill='x', padx=(0, 12), pady=2)
            mark = tk.Frame(row, bg=BG, width=self.px(5))
            mark.pack(side='left', fill='y')
            pill = tk.Frame(row, bg=BG, cursor='hand2')
            pill.pack(side='left', fill='x', expand=True, padx=(self.px(9), 0))
            widgets = [row, pill]
            if self.font_icon:
                icon = tk.Label(pill, text=NAV_ICONS[name], bg=BG, fg=MUTED, font=self.font_icon,
                                padx=self.px(12), pady=self.px(9), cursor='hand2')
                icon.pack(side='left')
                self.nav_icons[name] = icon
                widgets.append(icon)
            item = tk.Label(pill, text=title, bg=BG, fg=TEXT, anchor='w', font=self.font_ui_md,
                            padx=self.px(2 if self.font_icon else 14), pady=self.px(9), cursor='hand2')
            item.pack(side='left', fill='x', expand=True)
            widgets.append(item)
            for widget in widgets:
                widget.bind('<Button-1>', lambda _e, n=name: self.show(n))
                widget.bind('<Enter>', lambda _e, n=name: self._nav_hover(n, True))
                widget.bind('<Leave>', lambda _e, n=name: self._nav_hover(n, False))
            self.nav[name], self.nav_pills[name], self.nav_marks[name] = item, pill, mark
        tk.Frame(side, bg=BG).pack(fill='both', expand=True)
        self.side = side
        self.side_note = tk.Label(side, text=_('Native port: the original PS4 game code runs directly on Windows.'),
                                  bg=BG, fg=MUTED, font=('Segoe UI', 9), justify='left',
                                  wraplength=side_w - 36)
        self.side_note.pack(anchor='w', padx=18, pady=(0, 18))

        tk.Frame(self.root, bg=LINE, width=self.px(2)).pack(side='left', fill='y')
        right = tk.Frame(self.root, bg=SURFACE)
        right.pack(side='left', fill='both', expand=True)
        bar = tk.Frame(right, bg=PANEL, height=self.px(78))
        bar.pack(fill='x', side='bottom')
        bar.pack_propagate(False)
        tk.Frame(bar, bg=ACCENT, height=self.px(3)).pack(fill='x')
        dock = tk.Frame(bar, bg=PANEL)
        dock.pack(fill='both', expand=True)
        self.status = tk.Label(dock, text='', bg=PANEL, fg=MUTED, font=('Segoe UI', 10), anchor='w', justify='left')
        self.status.pack(side='left', padx=24, pady=14)
        self.play_button = self.pill(dock, _('Play'), self.play, kind='primary', background=PANEL,
                                     padding=(30, 9), icon='\ue768' if self.font_icon else None)
        self.play_button.pack(side='right', padx=(10, 22), pady=12)
        self.stop_button = self.pill(dock, _('Stop'), self.stop, background=PANEL, padding=(24, 9),
                                     icon='\ue71a' if self.font_icon else None)
        self.stop_button.configure(state='disabled')
        self.stop_button.pack(side='right', pady=12)
        self.content = tk.Frame(right, bg=SURFACE)
        self.content.pack(fill='both', expand=True)

        self.pages, self.scrollers, self.page_cards = {}, {}, {}
        self.root.bind_all('<MouseWheel>', self.on_wheel)
        self.root.bind_class('TCombobox', '<MouseWheel>', self.on_wheel)
        self.build_play()
        self.build_game()
        self.build_display()
        self.build_controls()
        self.build_trophies()
        self.build_advanced()
        self.build_log()
        self.refresh()

    def _nav_style(self, name, active=False, hover=False):
        if active:
            bg, fg, icon = THEME['nav_active'], HIGHLIGHT, HIGHLIGHT
        elif hover:
            bg, fg, icon = THEME['nav_hover'], TEXT, ACCENT_HI
        else:
            bg, fg, icon = BG, MUTED, MUTED
        self.nav_pills[name].configure(bg=bg)
        self.nav[name].configure(bg=bg, fg=fg)
        if name in self.nav_icons:
            self.nav_icons[name].configure(bg=bg, fg=icon)
        self.nav_marks[name].configure(bg=HIGHLIGHT if active else ACCENT if hover else BG)

    def _nav_hover(self, name, inside):
        if name == self.current_page:
            return
        self._nav_style(name, hover=inside)

    def show(self, name):
        for page in self.pages.values():
            page.pack_forget()
        self.pages[name].pack(fill='both', expand=True)
        self.current_page = name
        for n in self.nav:
            self._nav_style(n, active=(n == name))
        if name == 'play':
            self.refresh()
        elif name == 'trophies':
            self.trophy_info.clear()  # the game folder or the language may have changed
            self.trophy_state = None
            self.render_trophies()

    def build_play(self):
        tk = self.tk
        page = tk.Frame(self.content, bg=SURFACE)
        self.pages['play'] = page
        self.hero = tk.Canvas(page, height=self.px(220), bg=SURFACE, highlightthickness=0, bd=0)
        self.hero.pack(fill='x')
        self.hero.bind('<Configure>', lambda _e: self.draw_hero())
        shell = tk.Frame(page, bg=SURFACE)
        shell.pack(fill='both', expand=True, padx=self.px(22), pady=(self.px(18), self.px(10)))
        row = tk.Frame(shell, bg=SURFACE)
        row.pack(fill='x', padx=self.px(22), pady=(0, self.px(8)))
        self.toggle(row, self.var('fullscreen'), SURFACE).pack(side='left')
        fullscreen = tk.Label(row, text=_('Fullscreen'), bg=SURFACE, fg=TEXT, font=self.font_ui, cursor='hand2')
        fullscreen.pack(side='left', padx=(self.px(10), 0))
        fullscreen.bind('<Button-1>', lambda _e: self.var('fullscreen').set(not self.var('fullscreen').get()))
        self.pill(row, _('Add to Steam'), self.add_to_steam, background=SURFACE, padding=(14, 6)).pack(
            side='left', padx=(self.px(24), 0))
        self.pill(row, _('Desktop shortcut'), self.shortcut, background=SURFACE, padding=(14, 6)).pack(
            side='left', padx=(self.px(8), 0))
        self.ready = tk.Label(shell, text='', bg=SURFACE, fg=MUTED, font=self.font_ui_sm,
                              wraplength=self.px(820), justify='left')
        self.ready.pack(anchor='w', padx=self.px(22), pady=(self.px(8), self.px(16)))

    def draw_hero(self):
        """A plain banner: the game's name (param.sfo of the game folder, else the port's), its id and version."""
        c = self.hero
        c.delete('all')
        w, h = max(c.winfo_width(), 400), int(c['height'])
        c.create_rectangle(0, 0, w, h, fill=THEME['banner'], outline='')
        # Speed lines: plain diagonal bands towards the right edge.
        step = self.px(46)
        for i, x in enumerate(range(w // 2, w + h, step)):
            c.create_polygon(x, 0, x + self.px(14 + 6 * (i % 3)), 0, x - h + self.px(14 + 6 * (i % 3)), h, x - h, h,
                             fill=THEME['banner_lines'], outline='')
        c.create_rectangle(0, h - self.px(6), w, h, fill=ACCENT, outline='')
        c.create_rectangle(0, h - self.px(10), w, h - self.px(6), fill=HIGHLIGHT, outline='')
        info = self.info
        title = info['title'] if info else NAME
        sub = (f"{info['id']}  ·  {_('version')} {info['version']}" if info
               else _('Set your game folder on the Game page'))
        x = self.px(34)
        c.create_text(x, h // 2 - self.px(14), text=title, anchor='sw', fill=TEXT, font=self.font_hero,
                      width=w - 2 * x)
        c.create_text(x, h // 2 + self.px(4), text=sub, anchor='nw', fill=HIGHLIGHT, font=self.font_brand_md)

    def build_game(self):
        f = self.page('game', _('Game'), _('Your own decrypted dump of the game.'))
        self.folder(f, 'game_dir', _('Game folder'), _('The folder with eboot.bin'),
                    _('The folder with eboot.bin, sce_sys and sce_module.'),
                    on_change=self.refresh)
        self.folder(f, 'user_dir', _('Saves folder'), _('Where saves and the shader cache are kept'),
                    _('Empty: the user folder next to the launcher.'))
        self.check(f, 'portable', _('Portable: keep the launcher settings in this folder'), _(PORTABLE_HINT))
        self.var('portable').trace_add('write', lambda *_a: self.set_portable(self.var('portable').get()))
        self.section(f, _('Console'))
        self.row(f, _('Language'), self.choice(f, 'language', LANGUAGES, 30),
                 _('The language the PS4 would be set to; the games use it for text and speech.'))
        name = self.ttk.Entry(f, textvariable=self.var('player_name'), width=30)
        self.row(f, _('Player name'), name, _('Shown where the game uses the PSN name.'))
        self.check(f, 'offline_player_id', _("A local player ID instead of 'signed out'"),
                   _("The game gets a local player name and ID instead of 'signed out'. Nothing goes online."))

    def build_display(self):
        f = self.page('display', _('Display'), _('How the game window is shown.'))
        self.check(f, 'fullscreen', _('Fullscreen'), _('Alt+Enter switches between window and fullscreen while you play.'))
        self.check(f, 'pause_in_background', _('Pause in the background'),
                   _('The game stands still while its window is minimized or another window has the focus, and its '
                     'pause menu opens when you come back to gameplay.'))
        self.row(f, _('Presentation'), self.choice(f, 'present_mode', PRESENT_MODES, 34),
                 _('Mailbox shows each frame as soon as it is ready without tearing; FIFO waits for the display.'))
        self.row(f, _('Low latency'), self.choice(f, 'low_latency', LOW_LATENCY, 34),
                 _('NVIDIA Reflex on GeForce cards, AMD Anti-Lag 2 on Radeon cards (with a recent driver). '
                   'The game waits to read the controller until the GPU is ready for the next frame, so '
                   'what you press shows sooner. It helps most when the GPU is the limit; the FPS '
                   'counter shows it when it is on.'))
        self.check(f, 'show_fps', _('Show the FPS counter'))
        self.section(f, _('Resolution'))
        self.row(f, _('Window size'), self.choice(f, 'window_size', WINDOW_SIZES, 34),
                 _('The window\'s size in windowed mode. The game draws at 1920 × 1080; a larger window, or '
                   'fullscreen on a 1440p or 4K screen, gets the image upscaled to fit.'))
        self.row(f, _('Texture filtering'), self.choice(f, 'anisotropy', ANISOTROPY, 34),
                 _('Anisotropic filtering: floors, roads and walls seen at a shallow angle stay sharp '
                   'into the distance.'))
        self.row(f, _('Upscaling'), self.choice(f, 'scaler', SCALERS, 34),
                 _('FSR 1 keeps edges sharp when the image is enlarged; bilinear is softer.'))
        self.row(f, _('Sharpening'), self.choice(f, 'sharpening', SHARPENING, 34),
                 _('AMD RCAS on the final picture (after FSR 1 when the image is enlarged, also at native size).'))
        self.section(f, _('Audio'))
        self.row(f, _('Speakers'), self.choice(f, 'speakers', SPEAKERS, 34),
                 _('What the games are told the speakers are, which sets the choices in their Audio Output '
                   'menu (stereo, 5.1, 7.1). Automatic follows the Windows speaker configuration of the '
                   'default playback device; set it to 5.1 or 7.1 when the games only offer stereo.'))

    def build_controls(self):
        f = self.page('controls', _('Controls'),
                      _('Keyboard, mouse and controller. They work together; changes apply when the game starts.'))
        self.key_buttons = {}
        self.capturing = None
        self.section(f, _('Mouse'), top=6)
        self.check(f, 'mouse_look', _('Look around with the mouse'),
                   _('The cursor stays in the game window; hold Left Alt (or switch windows) to free it. '
                     'Insert opens the in-game settings menu.'))
        from port_widgets import Slider
        self.row(f, _('Mouse sensitivity'),
                 Slider(self.tk, self.target(f), self.var('mouse_sensitivity'), MOUSE_SENS_MIN, MOUSE_SENS_MAX, 0.05,
                        COLORS, self.px, self.font_ui_md, width=300, log=True, entry=True),
                 _('How far the camera turns for a mouse movement; 1.00 is the default. Drag the slider or '
                   'type a number (0.1 to 10) for a faster turn.'))
        self.row(f, _('Aiming sensitivity'),
                 Slider(self.tk, self.target(f), self.var('mouse_aim_sensitivity'), MOUSE_RATIO_MIN, MOUSE_RATIO_MAX,
                        0.05, COLORS, self.px, self.font_ui_md, width=300, log=True, entry=True),
                 _('Times the mouse sensitivity while aiming (right mouse button or L2): 1.00 turns as fast '
                   'as looking around, 0.50 half as fast for finer aim. The in-game menu (Insert) changes it '
                   'while you play.'))
        self.row(f, _('Vertical sensitivity'),
                 Slider(self.tk, self.target(f), self.var('mouse_vertical'), MOUSE_RATIO_MIN, MOUSE_RATIO_MAX,
                        0.05, COLORS, self.px, self.font_ui_md, width=300, log=True, entry=True),
                 _('Times the sensitivity for moving the mouse up and down, looking and aiming: 1.00 is the '
                   'same as sideways.'))
        self.check(f, 'mouse_invert_y', _('Invert the mouse vertically'))

        self.section(f, _('Keyboard and mouse buttons'))
        self.note(f, _('Click a box, then press a key or a mouse button (the wheel counts too). '
                       '✕ removes a binding. Each action can have two.'), top=2)
        card = self.target(f)
        table = self.tk.Frame(card, bg=CARD)
        table.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(10, 0))
        rows = [(a, t) for a, t, _k, _p in BUTTON_ACTIONS] + [(a, t) for a, t, _k in STICK_ACTIONS]
        for r, (action, title) in enumerate(rows):
            self.ttk.Label(table, text=_(title)).grid(row=r, column=0, sticky='w', padx=(0, 24), pady=3)
            for slot in (0, 1):
                button = self.tk.Button(table, width=16, relief='flat', bg=CARD_HI, fg=TEXT,
                                        activebackground=THEME['button_hi'], activeforeground=TEXT,
                                        font=self.font_ui, cursor='hand2', bd=0, padx=8, pady=4,
                                        command=lambda a=action, i=slot: self.capture_key(a, i))
                button.grid(row=r, column=1 + slot * 2, sticky='w', pady=3)
                clear = self.tk.Label(table, text='\ue711' if self.font_icon else '✕', bg=CARD, fg=MUTED,
                                      font=self.font_icon_sm or self.font_ui, cursor='hand2', padx=8)
                clear.grid(row=r, column=2 + slot * 2, sticky='w', padx=(2, 10))
                clear.bind('<Button-1>', lambda _e, a=action, i=slot: self.set_key(a, i, ''))
                clear.bind('<Enter>', lambda _e, w=clear: w.configure(fg=TEXT))
                clear.bind('<Leave>', lambda _e, w=clear: w.configure(fg=MUTED))
                self.key_buttons[(action, slot)] = button
        self.show_keys()
        holder = self.tk.Frame(card, bg=CARD)
        holder.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(12, 0))
        self.pill(holder, _('Default keys'), self.reset_keys).pack(side='left')
        self.row(f, _('Walk speed'),
                 Slider(self.tk, self.target(f), self.var('walk_speed'), WALK_SPEED_MIN, WALK_SPEED_MAX, 5,
                        COLORS, self.px, self.font_ui_md, fmt='{:.0f}', width=300, suffix='%'),
                 _('How far the walk key pushes the stick. Default is 65%; below about 55% the games do not move the character.'))

        self.section(f, _('Controller'))
        self.note(f, _('Which controller button gives each PS4 button (Xbox / PlayStation names).'), top=2)
        self.pad_vars = {}
        for action, title, _k, _p in BUTTON_ACTIONS:
            var = self.tk.StringVar(value=(self.app.get('pad_bindings') or {}).get(action, DEFAULT_PAD[action]))
            self.pad_vars[action] = var
            values = [v for v, _t in PAD_BUTTONS]
            box = self.ttk.Combobox(f, values=[_(t) for _v, t in PAD_BUTTONS], state='readonly', width=26)
            box.current(values.index(var.get()) if var.get() in values else values.index('none'))
            box.bind('<<ComboboxSelected>>', lambda _e, b=box, v=var: v.set(values[b.current()]))
            var.trace_add('write', lambda *_a, b=box, v=var: b.current(values.index(v.get())))
            self.row(f, _(title), box)
        self.check(f, 'pad_invert_y', _('Invert the right stick vertically'))
        self.check(f, 'pad_background', _('Keep the controller working in the background'),
                   _('The game takes the controller also while another window is in front (the game on one '
                     'screen, other programs on the other). The keyboard and mouse only work while the game '
                     'window is in front.'))
        card = self.target(f)
        holder = self.tk.Frame(card, bg=CARD)
        holder.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(12, 0))
        self.pill(holder, _('Default controller buttons'), self.reset_pad).pack(side='left')

        self.section(f, _('Vibration'))
        self.controller_name = self.ttk.Label(self.target(f), text=_('Detecting…'))
        self.row(f, _('Controller'), self.controller_name)
        self.controller_status = self.ttk.Label(self.target(f), text=_('Checking vibration support…'),
                                                style='Muted.TLabel')
        self.row(f, _('Status'), self.controller_status)
        self.check(f, 'pad_vibration', _('Controller vibration'),
                   _('The setting applies the next time the game starts.'))
        self.row(f, _('Vibration intensity'),
                 Slider(self.tk, self.target(f), self.var('pad_vibration_strength'), 0, 100, 5,
                        COLORS, self.px, self.font_ui_md, fmt='{:.0f}', width=300, suffix='%'))
        card = self.target(f)
        holder = self.tk.Frame(card, bg=CARD)
        holder.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(12, 0))
        self.controller_refresh_button = self.pill(holder, _('Detect controller'), self.detect_controller)
        self.controller_refresh_button.pack(side='left')
        self.controller_test_button = self.pill(holder, _('Test vibration'),
                                                lambda: self.detect_controller(test=True))
        self.controller_test_button.pack(side='left', padx=(8, 0))
        self.controller_test_button.configure(state='disabled')

    def key_list(self, action):
        value = key_bindings(self.app).get(action, '')
        parts = (value.split('|') + ['', ''])[:2]
        return [p.strip() for p in parts]

    def show_keys(self):
        for (action, slot), button in self.key_buttons.items():
            if self.capturing == (action, slot):
                button.configure(text=_('Press a key…'), bg=ACCENT, fg=THEME['on_accent'])
            else:
                name = self.key_list(action)[slot]
                button.configure(text=name or '—', bg=CARD_HI, fg=TEXT if name else MUTED)

    def set_key(self, action, slot, name):
        keys = self.key_list(action)
        keys[slot] = name
        if name:  # one binding per key: taken from the action that had it
            bindings = dict(self.app.get('key_bindings') or {})
            for other in DEFAULT_KEYS:
                if other == action:
                    continue
                others = self.key_list(other)
                if name in others:
                    others = ['' if k == name else k for k in others]
                    bindings[other] = '|'.join(others).strip('|') if any(others) else ''
            self.app['key_bindings'] = bindings
        if not keys[0] and keys[1]:
            keys = [keys[1], '']
        bindings = dict(self.app.get('key_bindings') or {})
        bindings[action] = '|'.join(k for k in keys if k)
        self.app['key_bindings'] = bindings
        self.capturing = None
        self.release_capture()
        self.show_keys()

    def capture_key(self, action, slot):
        self.release_capture()
        self.capturing = (action, slot)
        self.show_keys()
        # The click that opened the capture must not be taken as the binding.
        self.root.after(200, self.arm_capture)

    def arm_capture(self):
        if not self.capturing:
            return
        self.root.bind_all('<KeyPress>', self.captured_key)
        self.root.bind_all('<ButtonPress>', self.captured_button)
        self.poll_side_buttons(side_buttons())

    def poll_side_buttons(self, held):
        """Tk on Windows never reports the side buttons (XBUTTON1/2: no <Button-4/5> event), so they
        are read from the system while a binding is being captured. `held`: their state a moment ago."""
        if not self.capturing:
            return
        down = side_buttons()
        if self.root.focus_displayof():  # only while the launcher is the active window
            for index, name in enumerate(('Mouse 4', 'Mouse 5')):
                if down[index] and not held[index]:
                    self.set_key(*self.capturing, name)
                    return
        self.side_poll = self.root.after(15, self.poll_side_buttons, down)

    def release_capture(self):
        for sequence in ('<KeyPress>', '<ButtonPress>'):
            self.root.unbind_all(sequence)
        if getattr(self, 'side_poll', None):
            self.root.after_cancel(self.side_poll)
            self.side_poll = None

    def captured_key(self, event):
        sym = event.keysym
        if sym in RESERVED_KEYS:
            self.status.configure(text=_(RESERVED_KEYS[sym]), fg=HIGHLIGHT)
            return 'break'
        name = WIN_NUMPAD.get(event.keycode) if sys.platform == 'win32' else None
        name = name or TK_KEYS.get(sym)
        if not name and len(sym) == 1 and sym.isalnum():
            name = sym.upper()
        if not name and sym.startswith('F') and sym[1:].isdigit():
            name = sym
        if not name and sym.startswith('KP_') and sym[3:].isdigit():
            name = f'Keypad {sym[3:]}'
        if name:
            self.set_key(*self.capturing, name)
        return 'break'

    def captured_button(self, event):
        # 4 and 5 as other toolkits number the side buttons; 8 and 9 as X11 does
        name = {1: 'Mouse Left', 2: 'Mouse Middle', 3: 'Mouse Right', 4: 'Mouse 4', 5: 'Mouse 5',
                8: 'Mouse 4', 9: 'Mouse 5'}.get(event.num)
        if name:
            self.set_key(*self.capturing, name)
        return 'break'

    def captured_wheel(self, event):
        self.set_key(*self.capturing, 'Wheel Up' if event.delta > 0 else 'Wheel Down')
        return 'break'

    def show_imported_controls(self):
        """After game_environment took the in-game menu's controls in (import_game_controls): the Controls page shows
        them, so a later collect() keeps them."""
        for key in ('mouse_look', 'mouse_invert_y') + GAME_CONTROLS_VALUES:
            if key in self.vars:
                self.vars[key].set(self.app[key])
        if getattr(self, 'key_buttons', None):
            self.show_keys()

    def reset_keys(self):
        self.app['key_bindings'] = {}
        self.capturing = None
        self.release_capture()
        self.show_keys()

    def reset_pad(self):
        for action, var in self.pad_vars.items():
            var.set(DEFAULT_PAD[action])

    # ---- trophies ----------------------------------------------------------------------------
    def build_trophies(self):
        tk = self.tk
        f = self.page('trophies', _('Trophies'),
                      _("The game's own trophy list. A trophy shows here, and as a notice in the game, "
                        'when you earn it.'))
        self.trophy_filter = 'all'
        self.trophy_icons, self.trophy_state, self.trophy_info = {}, None, {}
        bar = tk.Frame(f, bg=SURFACE)
        bar.grid(row=self.next_row(f), column=0, columnspan=2, sticky='we', pady=(0, self.px(10)))
        self.trophy_filters = {}
        for name, title in (('locked', _('Locked')), ('earned', _('Earned')), ('all', _('All'))):
            button = self.pill(bar, title, lambda n=name: self.set_trophy_filter(n), background=SURFACE,
                               padding=(14, 7))
            button.pack(side='right', padx=(8, 0))
            self.trophy_filters[name] = button
        self.trophy_summary = tk.Label(f, text='', bg=SURFACE, fg=MUTED, font=self.font_ui, anchor='w',
                                       justify='left')
        self.trophy_summary.grid(row=self.next_row(f), column=0, columnspan=2, sticky='we', pady=(0, self.px(10)))
        self.trophy_body = tk.Frame(f, bg=SURFACE)
        self.trophy_body.grid(row=self.next_row(f), column=0, columnspan=2, sticky='we')
        self.root.after(1500, self.poll_trophies)

    def trophy_user_dir(self):
        return Path(self.var('user_dir').get().strip() or DATA_DIR / 'user')

    def trophy_info_for(self):
        """The game's trophy list (texts in the console language), made from its trophy pack in the game
        folder when it is not there yet; None without a pack."""
        s = self.current()
        folder = game_folder(s)
        if not folder:
            return None
        out = DATA_DIR / 'out' / Path(GAME_EXE).stem.split('-')[0] / 'trophy'
        language = str(s.get('language') or '1')
        try:
            trophies.prepare(folder, 'game', out, int(language) if language.isdigit() else 1, True)
        except Exception:  # a broken pack must not break the launcher
            return None
        info = trophies.read_cache(out)
        if info:
            info['folder'] = out
        return info

    def trophy_icon(self, info, number, size, earned):
        """The trophy's icon from the cache folder (dimmed while it is locked)."""
        name = (info['npcommid'], number, size, earned)
        if name not in self.trophy_icons:
            image = None
            try:
                from PIL import Image, ImageEnhance, ImageTk
                with Image.open(info['folder'] / f'TROP{number:03d}.PNG') as source:
                    icon = source.convert('RGBA').resize((size, size), Image.LANCZOS)
                if not earned:
                    icon = ImageEnhance.Brightness(ImageEnhance.Color(icon).enhance(0.15)).enhance(0.55)
                image = ImageTk.PhotoImage(icon)
            except (ImportError, OSError):
                pass
            self.trophy_icons[name] = image
        return self.trophy_icons[name]

    @staticmethod
    def mark_pill(button, on):
        kind = 'primary' if on else 'secondary'
        if button.kind != kind:
            button.kind = kind
            button.draw()

    def set_trophy_filter(self, name):
        self.trophy_filter, self.trophy_state = name, None
        self.render_trophies()

    def render_trophies(self, force=False):
        """Redraws the list when what it shows changed."""
        info = self.trophy_info.get('game')
        if info is None or force:
            info = self.trophy_info['game'] = self.trophy_info_for() or False
        unlocked = trophies.read_unlocks(self.trophy_user_dir(), info['npcommid']) if info else {}
        state = (self.trophy_filter, tuple(sorted(unlocked.items())), bool(info))
        for name, button in self.trophy_filters.items():
            self.mark_pill(button, name == self.trophy_filter)
        if state == self.trophy_state:
            return
        self.trophy_state = state
        tk = self.tk
        for child in self.trophy_body.winfo_children():
            child.destroy()
        if not info:
            self.trophy_summary.configure(text='')
            self.note_in(self.trophy_body, _('No trophy list for this game. Set the game folder on the Game page '
                                             '(it needs sce_sys/trophy/trophy00.trp).'))
            return
        progress = trophies.progress(info, unlocked)
        grades = '   '.join(f"{_(trophies.GRADE_NAMES[g])} {progress['earned'][g]}/{progress['total'][g]}"
                            for g in 'PGSB' if progress['total'][g])
        self.trophy_summary.configure(
            text=info['title'] + '\n' + _('{} of {} earned · {}%').format(
                progress['count'], len(info['trophies']), progress['percent']) + f'   ·   {grades}')
        shown = 0
        size = self.px(52)
        for number, grade, hidden, name, detail in info['trophies']:
            when = unlocked.get(number)
            if (self.trophy_filter == 'earned') != (when is not None) and self.trophy_filter != 'all':
                continue
            shown += 1
            if hidden and when is None:
                name, detail = _('Hidden trophy'), _('Keep playing to find out how to earn it.')
            card = tk.Frame(self.trophy_body, bg=CARD, highlightthickness=2, highlightbackground=LINE)
            card.pack(fill='x', pady=(0, 6))
            icon = self.trophy_icon(info, number, size, when is not None)
            if icon:
                tk.Label(card, image=icon, bg=CARD).pack(side='left', padx=(10, 12), pady=8)
            side = tk.Frame(card, bg=CARD)
            side.pack(side='right', padx=(10, 16))
            color = TROPHY_COLORS.get(grade, MUTED) if when is not None else MUTED
            tk.Label(side, text=_(trophies.GRADE_NAMES.get(grade, 'Bronze')), bg=CARD, fg=color,
                     font=('Segoe UI Semibold', 9)).pack(anchor='e')
            tk.Label(side, text=time.strftime('%d %b %Y', time.localtime(when)) if when is not None else _('Locked'),
                     bg=CARD, fg=MUTED, font=self.font_ui_sm).pack(anchor='e', pady=(2, 0))
            middle = tk.Frame(card, bg=CARD)
            middle.pack(side='left', fill='x', expand=True, pady=8)
            tk.Label(middle, text=name, bg=CARD, fg=TEXT if when is not None else MUTED, anchor='w',
                     font=self.font_ui_md).pack(anchor='w')
            tk.Label(middle, text=detail, bg=CARD, fg=MUTED, font=self.font_ui_sm, justify='left', anchor='w',
                     wraplength=self.px(520)).pack(anchor='w', pady=(1, 0))
        if not shown:
            self.note_in(self.trophy_body, _('Nothing here yet.') if self.trophy_filter == 'earned'
                         else _('Every trophy is earned.'))

    def note_in(self, parent, text):
        self.tk.Label(parent, text=text, bg=SURFACE, fg=MUTED, font=self.font_ui, anchor='w', justify='left',
                      wraplength=self.px(640)).pack(anchor='w', pady=(8, 0))

    def poll_trophies(self):
        """Every 1.5 s while the page is open: the game writes an unlock as it happens."""
        if self.current_page == 'trophies':
            try:
                self.render_trophies()
            except Exception:
                pass
        self.root.after(1500, self.poll_trophies)

    def build_advanced(self):
        f = self.page('advanced', _('Advanced'), _('Maintenance and options for testing.'))
        self.section(f, _('Launcher language'), top=2)
        self.row(f, _('Interface language'),
                 self.choice(f, 'ui_language', port_i18n.LANGUAGES, 24, self.change_ui_language),
                 _('This changes only the launcher. The game language is selected on the Game page.'))
        self.check(f, 'close_on_play', _('Close the launcher when the game starts'))
        extra = self.ttk.Entry(f, textvariable=self.var('extra_env'), width=60)
        self.row(f, _('Environment'), extra, _('Extra variables for the game, NAME=value separated by spaces.'))
        self.section(f, _('Shader cache'))
        self.note(f, _('Compiled shaders are kept so the game does not stutter again. Clear the cache only '
                       'when the picture is broken after an update.'), top=2)
        card = self.target(f)
        holder = self.tk.Frame(card, bg=CARD)
        holder.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(12, 0))
        self.pill(holder, _('Clear shader cache'), self.clear_cache).pack(side='left')
        self.pill(holder, _('Open the saves folder'),
                  lambda: self.open_path(self.var('user_dir').get(), 'user_dir')).pack(side='left', padx=(8, 0))
        if UPDATES:
            self.section(f, _('Updates'))
            self.check(f, 'check_updates', _('Look for a new version when the launcher starts'))
            card = self.target(f)
            holder = self.tk.Frame(card, bg=CARD)
            holder.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(12, 0))
            self.pill(holder, _('Check for updates'),
                      lambda: threading.Thread(target=self.check_update, args=(True,), daemon=True).start()
                      ).pack(side='left')
            self.pill(holder, _('Releases page'), lambda: webbrowser.open(RELEASES_PAGE)).pack(side='left', padx=(8, 0))
            self.pill(holder, _("What's new"), self.show_notes).pack(side='left', padx=(8, 0))
        self.section(f, _('Reset'))
        self.note(f, _('Puts every display, controls, game and advanced option back to its default. The game '
                       'folder, the saves folder, the console and launcher languages and the player name stay as '
                       'they are. Your saves are not touched.'), top=2)
        card = self.target(f)
        holder = self.tk.Frame(card, bg=CARD)
        holder.grid(row=self.next_row(card), column=0, columnspan=2, sticky='w', pady=(12, 0))
        self.pill(holder, _('Reset all settings'), self.ask_reset).pack(side='left')
        self.reset_confirm = self.tk.Frame(holder, bg=CARD)
        self.tk.Label(self.reset_confirm, text=_('Reset every setting to its default?'), bg=CARD, fg=HIGHLIGHT,
                      font=self.font_ui).pack(side='left')
        self.pill(self.reset_confirm, _('Reset'), self.reset_all).pack(side='left', padx=(12, 0))
        self.pill(self.reset_confirm, _('Cancel'), self.cancel_reset).pack(side='left', padx=(8, 0))

    def build_log(self):
        tk = self.tk
        page = tk.Frame(self.content, bg=SURFACE)
        self.pages['log'] = page
        shell = tk.Frame(page, bg=SURFACE)
        shell.pack(fill='both', expand=True, padx=self.px(18), pady=(self.px(14), self.px(14)))
        head = tk.Frame(shell, bg=SURFACE)
        head.pack(fill='x', padx=self.px(26), pady=(self.px(18), self.px(14)))
        tk.Label(head, text=_('Log'), bg=SURFACE, fg=TEXT, font=self.font_title).pack(side='left')
        self.pill(head, _('Copy'), self.copy_log, background=SURFACE, padding=(16, 6)).pack(side='right')
        body = tk.Frame(shell, bg=SURFACE)
        body.pack(fill='both', expand=True, padx=self.px(26), pady=(0, self.px(8)))
        self.log = tk.Text(body, bg=CARD, fg=THEME['log_text'], insertbackground=TEXT, font=('Cascadia Mono', 9), wrap='none',
                           relief='flat', state='disabled', highlightbackground=LINE, highlightthickness=1,
                           padx=self.px(12), pady=self.px(10))
        bar = self.ttk.Scrollbar(body, orient='vertical', command=self.log.yview)
        self.log.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.log.pack(fill='both', expand=True)

    def current(self):
        """The settings as they stand on screen (not yet saved)."""
        return {**self.app, **{key: v.get() for key, v in self.vars.items()}}

    def refresh(self):
        """The banner, the ready line and the status for the current choices."""
        s = self.current()
        self.info = info = game_info(game_folder(s))
        if not info:
            ready = _('Choose the game folder (the one with eboot.bin) on the Game page.')
        else:
            ready = f"{info['title']} · {info['id']} · {_('version')} {info['version']}"
        self.ready.configure(text=ready)
        if not self.process:
            self.status.configure(text=_('Ready: {}').format(info['title']) if info else _('No game folder yet.'),
                                  fg=MUTED)
        self.draw_hero()

    # ---- actions -----------------------------------------------------------------------------
    def change_ui_language(self):
        """Save and rebuild every label as soon as the interface language changes."""
        global UI_LANGUAGE
        page = self.current_page or 'advanced'
        self.save_settings()  # a locked settings file must not keep the old language on screen
        UI_LANGUAGE = port_i18n.language_code(self.app['ui_language'])
        self.rebuild(page)

    def ask_reset(self):
        """Reset all settings, step one: the confirmation line beside the button."""
        self.reset_confirm.pack(side='left', padx=(self.px(16), 0))

    def cancel_reset(self):
        self.reset_confirm.pack_forget()

    def reset_all(self):
        """Reset all settings, step two: every option back to its default (reset_settings keeps the folders,
        the languages and the player name), saved, and the pages built again."""
        new = reset_settings(self.current())
        self.app.clear()
        self.app.update(new)
        self.vars = {}
        self.pad_vars = None  # (collect must not write the old controller buttons back)
        self.save_settings()
        self.rebuild('advanced')
        self.status.configure(text=_('All settings are back to their defaults.'), fg=HIGHLIGHT)

    def rebuild(self, page):
        """Every page built again from the settings (a new interface language, a reset)."""
        for child in self.root.winfo_children():
            child.destroy()
        # The rebuild drops the widgets these point at: a kept update_box hid the offer and made
        # "Check for updates" do nothing until a restart; the new hide box needs its trace again.
        self.vars = {}
        self.update_box = self.notes_window = None
        self.notes_hide_traced = False
        self.build()
        self.show(page)
        self.refresh()
        if self.update_offer:
            self.offer_update(*self.update_offer)
        if self.process:
            self.play_button.configure(state='disabled')
            self.stop_button.configure(state='normal')
            self.status.configure(text=_('The game is running.') if self.entered
                                  else _('Preparing the game; it opens in its own window…'), fg=HIGHLIGHT)
        self.detect_controller()

    def set_portable(self, on):
        """Moves the launcher's settings between %APPDATA% and launcher_settings.json next to the launcher."""
        global CONFIG_DIR, CONFIG_FILE
        if on == (CONFIG_FILE == PORTABLE_FILE):
            return
        appdata = Path(os.environ.get('APPDATA') or os.path.expanduser('~')) / 'ps4port-launcher'
        old_file = CONFIG_FILE
        CONFIG_DIR, CONFIG_FILE = (DATA_DIR, PORTABLE_FILE) if on else (appdata, appdata / 'settings.json')
        try:
            self.collect()   # writes the settings to the new place
            if not on:
                PORTABLE_FILE.unlink(missing_ok=True)
        except OSError as error:
            CONFIG_DIR, CONFIG_FILE = old_file.parent, old_file
            self.var('portable').set(not on)
            self.messagebox.showerror(NAME, _('Could not move the launcher settings: {}').format(error))

    def collect(self):
        for key, v in self.vars.items():
            self.app[key] = v.get()
        if getattr(self, 'pad_vars', None):
            self.app['pad_bindings'] = {a: v.get() for a, v in self.pad_vars.items()}
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        write_atomic(CONFIG_FILE, json.dumps(self.app, indent=2) + '\n')
        try:
            set_ini('show_fps', '1' if self.app['show_fps'] else '0')
        except OSError:
            pass

    def detect_controller(self, test=False):
        """Detect or briefly rumble the first SDL gamepad without starting the game renderer."""
        if self.process:
            self.controller_status.configure(text=_('Unavailable while the game is running.'))
            return
        probe = controller_probe_path()
        if not probe:
            self.controller_name.configure(text=_('Not available'))
            self.controller_status.configure(text=_('bb-probe.exe was not found.'))
            return
        self.controller_refresh_button.configure(state='disabled')
        self.controller_test_button.configure(state='disabled')
        self.controller_status.configure(text=_('Testing…') if test else _('Detecting…'))
        strength = vibration_strength(self.current())

        def work():
            command = [str(probe), '--controller-test', str(strength)] if test \
                else [str(probe), '--controller-info']
            try:
                result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                                        errors='replace', timeout=5, env=controller_probe_environment(probe),
                                        creationflags=NO_WINDOW)
                if result.returncode:
                    raise OSError(result.stderr.strip() or _('controller probe failed'))
                info, error = parse_controller_probe(result.stdout), ''
            except (OSError, subprocess.TimeoutExpired) as failure:
                info, error = None, str(failure)
            self.ui_calls.put(lambda: self.show_controller(info, error, test))
        threading.Thread(target=work, daemon=True).start()

    def show_controller(self, info, error, test):
        if self.process:
            self.controller_refresh_button.configure(state='disabled')
            self.controller_test_button.configure(state='disabled')
            self.controller_status.configure(text=_('Unavailable while the game is running.'))
            return
        self.controller_refresh_button.configure(state='normal')
        if error:
            self.controller_name.configure(text=_('Not available'))
            self.controller_status.configure(text=_('Could not detect the controller: {}').format(error[:120]))
            return
        if not info['connected']:
            self.controller_name.configure(text=_('No controller detected'))
            self.controller_status.configure(text=_('Connect a controller, then detect again.'))
            return
        self.controller_name.configure(text=info['name'] or _('Game controller'))
        self.controller_test_button.configure(state='normal' if info['rumble'] else 'disabled')
        if not info['rumble']:
            status = _('Connected · Vibration not supported')
        elif test:
            status = _('Connected · Vibration test completed') if info['tested'] \
                else _('Connected · Vibration test failed')
        else:
            status = _('Connected · Vibration supported')
        self.controller_status.configure(text=status)

    def play(self):
        if self.process:
            return
        self.collect()
        folder = game_folder(self.app)
        if not folder or not Path(folder).is_dir():
            self.messagebox.showerror(NAME, _('Choose the game folder with eboot.bin.'))
            self.show('game')
            return
        if not game_available(self.app):
            self.messagebox.showerror(NAME, _('This game is not in the chosen folder.'))
            return
        self.set_log('')
        env = game_environment(self.app)
        self.show_imported_controls()
        # The launcher closing itself after the start (close_on_play): the game writes its log file
        # itself. Through a pipe nobody read once the launcher was gone, the scripts' next print
        # (an in-game restart) failed and the game never started again (review 2026-11-01).
        closing = bool(self.app.get('close_on_play'))
        output, log = subprocess.PIPE, None
        if closing:
            try:
                log = open_run_log(Path(self.app.get('user_dir') or DATA_DIR / 'user'))
                log.write(log_header(self.app))
                log.flush()
                output = log
            except OSError:
                output = subprocess.DEVNULL
        try:
            self.process = subprocess.Popen(run_command(), cwd=PORT_DIR, env=env,
                                            stdin=subprocess.DEVNULL, stdout=output,
                                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        except OSError as error:
            self.append(_('Could not start: {}').format(error) + '\n')
            self.process = None
            return
        finally:
            if log:
                log.close()  # the game has its own handle
        self.job = GameJob(self.process)
        self.entered, self.last_problem, self.stopping = False, '', False
        self.exit_left = 0   # shader files the exit left unsaved
        if not closing:
            self.reader = threading.Thread(target=self.read_output, args=(self.process,), daemon=True)
            self.reader.start()
        self.play_button.configure(state='disabled')
        self.stop_button.configure(state='normal')
        self.controller_refresh_button.configure(state='disabled')
        self.controller_test_button.configure(state='disabled')
        self.status.configure(text=_('Preparing the game; it opens in its own window…'), fg=HIGHLIGHT)
        if closing:
            self.root.after(5000, self.root.destroy)

    def read_output(self, process):
        """Helper thread: the game's output to the Log page and to <saves folder>/last_run.log."""
        log = None
        header = log_header(self.app)
        self.output.put(header)  # also on the Log page: copied logs name the build too
        try:
            log_dir = Path(self.app.get('user_dir') or DATA_DIR / 'user')
            log = open_run_log(log_dir)
            log.write(header)
        except OSError:
            pass
        for raw in iter(process.stdout.readline, b''):
            text = raw.decode('utf-8', errors='replace')
            if not self.closed:  # nobody shows it once the window is closed (close())
                self.output.put(text)
            if log:
                log.write(text.replace('\r\n', '\n'))
        if log:
            log.close()
        self.output.put((process.wait(),))

    def drain_output(self):
        # One failing call (a widget a language change destroyed: TclError) must not stop this
        # pump, or the game's output and exit are never handled again.
        try:
            self.drain_once()
        except Exception as failure:  # noqa: BLE001
            print(f'launcher: {failure!r}', file=sys.stderr)
        self.root.after(100, self.drain_output)

    def drain_once(self):
        while not self.ui_calls.empty():
            try:
                self.ui_calls.get_nowait()()
            except Exception as failure:  # noqa: BLE001
                print(f'launcher: {failure!r}', file=sys.stderr)
        try:
            for _i in range(500):
                item = self.output.get_nowait()
                if isinstance(item, tuple):
                    code = item[0]
                    self.append(_('\n— the game exited (code {}) —\n').format(code))
                    self.process = None
                    if self.job:
                        self.job.close()
                    self.play_button.configure(state='normal')
                    self.stop_button.configure(state='disabled')
                    self.refresh()
                    if import_game_controls(self.app):   # changed in the game's menu: shown here, kept
                        self.show_imported_controls()
                        self.save_settings()
                        try:
                            write_input_ini(self.app)   # (the launcher's again: a change made here now is not taken back)
                        except OSError:
                            pass
                    self.detect_controller()
                    def crashed():
                        reason = self.last_problem or _('see the Log page')
                        self.status.configure(text=_('The game stopped: {}').format(reason[:110]),
                                              fg=THEME['error'])
                        self.show('log')
                    # It crashed (not Stop, not closing the window): say why, also with files left unsaved.
                    if not self.stopping and code != 0:
                        crashed()
                    elif self.exit_left:
                        self.status.configure(text=_('{} shader files were not saved; they are built again when '
                                                     'needed.').format(self.exit_left), fg=MUTED)
                    # It failed to start (not Stop, not closing the window): say why.
                    elif not self.stopping and not self.entered:
                        crashed()
                else:
                    stripped = item.strip()
                    if stripped.startswith(('STOP:', 'ERROR', 'GPU crash: the', 'Fault:')) or \
                            ('failed' in stripped and not stripped.startswith('GPU [')) or \
                            stripped.startswith(('No eboot.bin', 'No big', 'Set BB_GAME_DIR', 'bb-probe.exe not found')):
                        if not self.last_problem or stripped.startswith(('STOP:', 'GPU crash')):
                            self.last_problem = stripped
                    if 'Entering original x86-64 code' in item:
                        self.entered = True
                        self.status.configure(text=_('The game is running.'), fg=HIGHLIGHT)
                    elif item.startswith('Shader cache at exit: '):
                        # The game is saving the shader files still queued before it ends (as long as saving goes on).
                        words = item.split()
                        if 'saving' in words or words[-1] == 'left':
                            left = next((w for w in words if w.isdigit()), '')
                            self.status.configure(text=_('Saving the shader cache before the game ends: {} '
                                                         'left').format(left), fg=HIGHLIGHT)
                        elif 'left after' in item:
                            try:
                                self.exit_left = int(item.split('writes pending, ')[1].split()[0])
                            except (IndexError, ValueError):
                                self.exit_left = 0
                    self.append(item)
        except queue.Empty:
            pass

    def stop(self):
        if self.job:
            self.stopping = True
            self.job.terminate()

    def append(self, text):
        self.log.configure(state='normal')
        self.log.insert('end', text)
        lines = int(self.log.index('end-1c').split('.')[0])
        if lines > MAX_LOG_LINES:
            self.log.delete('1.0', f'{lines - MAX_LOG_LINES}.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def set_log(self, text):
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.insert('end', text)
        self.log.configure(state='disabled')

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log.get('1.0', 'end'))

    def open_path(self, path, key=None):
        if key == 'user_dir' and not path:
            path = DATA_DIR / 'user'
        path = Path(path or DATA_DIR)
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))

    # ---- release notes -------------------------------------------------------------------------
    def show_notes(self, notes=None, title=None):
        """Release notes in a window of their own: the notes' Markdown drawn simply (headings, bold, bullets,
        code); notes = [(version, text)], by default the ones this copy carries."""
        notes = release_notes() if notes is None else notes
        if not notes:
            if RELEASES_PAGE:
                webbrowser.open(RELEASES_PAGE)
            return
        tk = self.tk
        if getattr(self, 'notes_window', None) and self.notes_window.winfo_exists():
            self.notes_window.destroy()
        win = tk.Toplevel(self.root)
        self.notes_window = win
        win.title(title or _("What's new"))
        win.configure(bg=BG)
        win.geometry(f'{self.px(760)}x{self.px(680)}')
        win.transient(self.root)
        body = tk.Frame(win, bg=BG)
        body.pack(fill='both', expand=True, padx=self.px(16), pady=(self.px(16), self.px(10)))
        bar = tk.Scrollbar(body)
        bar.pack(side='right', fill='y')
        view = tk.Text(body, wrap='word', bg=CARD, fg=TEXT, relief='flat', highlightthickness=0, cursor='arrow',
                       padx=self.px(18), pady=self.px(14), font=self.font_ui, spacing1=self.px(2),
                       spacing3=self.px(2), yscrollcommand=bar.set)
        view.pack(side='left', fill='both', expand=True)
        bar.configure(command=view.yview)
        indent, step = self.px(10), self.px(18)
        view.tag_configure('version', foreground=HIGHLIGHT, font=self.font_brand_lg, spacing1=self.px(6),
                           spacing3=self.px(8))
        view.tag_configure('heading', foreground=HIGHLIGHT, font=self.font_brand_md, spacing1=self.px(12),
                           spacing3=self.px(4))
        view.tag_configure('bold', font=(self.font_ui[0], self.font_ui[1], 'bold'))
        view.tag_configure('code', font=('Consolas', self.font_ui[1]), foreground=MUTED)
        view.tag_configure('bullet', lmargin1=indent, lmargin2=indent + step)
        view.tag_configure('bullet2', lmargin1=indent + step, lmargin2=indent + 2 * step)
        view.tag_configure('note', foreground=MUTED, font=self.font_ui_sm)

        def inline(line, tags):
            line = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', line)  # a link: its text
            for part in re.split(r'(\*\*[^*]+\*\*|`[^`]+`)', line):
                if len(part) > 4 and part.startswith('**') and part.endswith('**'):
                    view.insert('end', part[2:-2], tags + ('bold',))
                elif len(part) > 2 and part.startswith('`') and part.endswith('`'):
                    view.insert('end', part[1:-1], tags + ('code',))
                elif part:
                    view.insert('end', part, tags)

        for i, (version, markdown) in enumerate(notes):
            view.insert('end', _('Version {}').format(version) + '\n', ('version',))
            lines = markdown.splitlines()
            for n, raw in enumerate(lines):
                line = raw.rstrip()
                if not line.strip():
                    view.insert('end', '\n')
                    continue
                if line.lstrip().startswith('#'):
                    view.insert('end', line.lstrip().lstrip('#').strip() + '\n', ('heading',))
                    continue
                bullet = re.match(r'^(\s*)[-*] (.*)$', line)
                if bullet:
                    level = 'bullet2' if len(bullet.group(1)) >= 2 else 'bullet'
                    view.insert('end', '\u2022  ' if level == 'bullet' else '\u2013  ', (level,))
                    inline(bullet.group(2).replace('\u21b3 ', ''), (level,))
                    view.insert('end', '\n', (level,))
                    continue
                # A paragraph under a bullet (indented) keeps the bullet's margin; the first lines (fork note,
                # installing) are smaller.
                tags = ('bullet2',) if raw.startswith('  ') else (('note',) if n < 4 else ())
                inline(line.strip(), tags)
                view.insert('end', '\n', tags)
            if i + 1 < len(notes):
                view.insert('end', '\n')
        view.configure(state='disabled')
        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill='x', padx=self.px(16), pady=(0, self.px(14)))
        self.pill(buttons, _('Close'), win.destroy, kind='primary').pack(side='right')
        self.pill(buttons, _('Releases page'), lambda: webbrowser.open(RELEASES_PAGE)).pack(side='right',
                                                                                          padx=(0, 8))
        # Don't show this after updates: the window then only opens from the version line or Advanced.
        hide = self.var('notes_hide_after_update')
        self.toggle(buttons, hide, background=BG).pack(side='left')
        label = tk.Label(buttons, text=_("Don't show this after updates"), bg=BG, fg=MUTED, font=self.font_ui,
                         cursor='hand2')
        label.pack(side='left', padx=(self.px(10), 0))
        label.bind('<Button-1>', lambda _e: hide.set(not hide.get()))
        if not getattr(self, 'notes_hide_traced', False):
            hide.trace_add('write', lambda *_a: self.save_settings())
            self.notes_hide_traced = True
        win.focus_set()

    def show_new_notes(self):
        """Once per version (the first start after an update or install): this version's notes."""
        self.app['notes_seen'] = VERSION
        try:
            self.collect()
        except OSError:
            pass
        current = [n for n in release_notes(1) if version_tuple(n[0]) == version_tuple(VERSION)]
        if current:
            self.show_notes(current)

    # ---- updates -------------------------------------------------------------------------------
    def check_update(self, manual=False):
        """Helper thread: asks GitHub for the newest release and offers it when it is newer."""
        try:
            version, url, page, body = latest_release()
        except (OSError, ValueError, KeyError) as failure:
            if manual:
                self.ui_calls.put(lambda error=failure: self.messagebox.showerror(
                    NAME, _('Could not check for updates: {}').format(error)))
            return

        def show():
            if version_tuple(version) > version_tuple(VERSION):
                self.offer_update(version, url, page, body)
            elif manual:
                self.messagebox.showinfo(NAME, _('You have the latest version ({}).').format(VERSION))
        self.ui_calls.put(show)

    def offer_update(self, version, url, page, body=''):
        if self.update_box and self.update_box.winfo_exists():
            return
        self.update_offer = (version, url, page, body)
        tk = self.tk
        text = _('Version {} is available.').format(version)
        if self.updating and self.update_text:
            text = self.update_text  # a download running through a language change
        box = tk.Frame(self.side, bg=CARD, highlightthickness=2, highlightbackground=ACCENT)
        self.update_label = tk.Label(box, text=text, bg=CARD, fg=HIGHLIGHT, font=self.font_ui_md,
                                     wraplength=self.px(190), justify='left')
        self.update_label.pack(anchor='w', padx=12, pady=(10, 8))
        buttons = tk.Frame(box, bg=CARD)
        buttons.pack(anchor='w', padx=12, pady=(0, 12))
        self.update_button = self.pill(buttons, _('Update'), lambda: self.install_update(version, url, page),
                                       kind='primary', padding=(14, 6))
        self.update_button.pack(side='left')
        if self.updating:
            self.update_button.configure(state='disabled')
        self.pill(buttons, _("What's new"),
                  lambda: self.show_notes([(version, body)]) if body else webbrowser.open(page),
                  padding=(12, 6)).pack(
            side='left', padx=(6, 0))
        box.pack(fill='x', padx=18, pady=(0, 14), before=self.side_note)
        self.update_box = box
        if not self.process:
            self.status.configure(text=_('Version {} is available.').format(version), fg=HIGHLIGHT)

    def install_update(self, version, url, page):
        if self.process:
            self.messagebox.showinfo(NAME, _('Close the game before updating.'))
            return
        if not FROZEN or not url:  # a source tree updates with git
            webbrowser.open(page)
            return
        if not self.messagebox.askyesno(NAME, _(
                'Install version {} now? The launcher closes, installs it and opens again. Saves and settings '
                'are kept.').format(version)):
            return
        self.update_button.configure(state='disabled')
        self.updating = True

        def progress(percent):
            self.update_text = _('Downloading version {}… {}%').format(version, percent)
            self.update_label.configure(text=self.update_text)

        def work():
            try:
                shutil.rmtree(UPDATE_DIR, ignore_errors=True)
                UPDATE_DIR.mkdir(parents=True, exist_ok=True)
                archive = UPDATE_DIR / 'update.zip'
                request = urllib.request.Request(url, headers={'User-Agent': 'ps4port-launcher'})
                with urllib.request.urlopen(request, timeout=60) as response, open(archive, 'wb') as out:
                    total, done, shown = int(response.headers.get('Content-Length') or 0), 0, -1
                    while chunk := response.read(1 << 20):
                        out.write(chunk)
                        done += len(chunk)
                        percent = done * 100 // total if total else 0
                        if percent != shown:
                            shown = percent
                            self.ui_calls.put(lambda p=percent: progress(p))
                with zipfile.ZipFile(archive) as package:
                    package.extractall(UPDATE_DIR / 'new')
                archive.unlink()
                new = next((p.parent for p in (UPDATE_DIR / 'new').rglob('PS4Port.exe')), None)
                if not new:
                    raise OSError('PS4Port.exe is missing from the download')
                # The new launcher copies itself over this installation once this one has closed.
                subprocess.Popen([str(new / 'PS4Port.exe'), '--install-update', str(PORT_DIR), str(os.getpid())],
                                 cwd=str(new), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
                self.ui_calls.put(self.close)
            except (OSError, zipfile.BadZipFile) as failure:
                def failed(error=failure):
                    self.updating, self.update_text = False, None
                    self.update_button.configure(state='normal')
                    self.update_label.configure(text=_('Version {} is available.').format(version))
                    self.messagebox.showerror(NAME, _('Update failed: {}').format(error))
                self.ui_calls.put(failed)
        threading.Thread(target=work, daemon=True).start()

    def clear_cache(self):
        """The cache folder is renamed at once (the next start finds none) and deleted on a thread. Deleting it here
        held the window for as long as the deletion took: minutes with a large cache, and the launcher looked hung."""
        if self.process:
            return
        cache = DATA_DIR / 'user' / 'cache'
        if cache.exists():
            try:
                cache.rename(cache.with_name(f'{CLEARED_CACHE}{time.time_ns()}'))
            except OSError as error:
                self.messagebox.showerror(NAME, str(error))
                return
            threading.Thread(target=delete_cleared_caches, daemon=True).start()
        self.messagebox.showinfo(NAME, _('Shader cache cleared. The next start stutters for a while as it is rebuilt.'))

    def shortcut(self):
        """A shortcut to the launcher on the desktop (PS4Port.lnk)."""
        if FROZEN:
            target, arguments, icon = sys.executable, '', f'{sys.executable},0'
        else:
            pythonw = Path(sys.executable).with_name('pythonw.exe')
            target = str(pythonw if pythonw.exists() else sys.executable)
            arguments, icon = Path(__file__).resolve(), PORT_DIR / 'launcher' / 'port.ico'
        script = ('$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath("Desktop")'
                  '+"\\PS4Port.lnk");'
                  f'$s.TargetPath="{target}";$s.WorkingDirectory="{PORT_DIR}";$s.IconLocation="{icon}";'
                  + (f"$s.Arguments='\"{arguments}\"';" if arguments else '') + '$s.Save()')
        result = subprocess.run(['powershell', '-NoProfile', '-Command', script], capture_output=True,
                                creationflags=NO_WINDOW)
        if result.returncode == 0:
            self.messagebox.showinfo(NAME, _('Shortcut created on the desktop.'))
        else:
            self.messagebox.showerror(NAME, result.stderr.decode(errors='replace')[:400])

    def add_to_steam(self):
        """The game in the Steam library (a non-Steam game that starts PS4Port.exe --play)."""
        import bbport_steam
        steam = bbport_steam.steam_folder()
        configs = bbport_steam.user_configs(steam) if steam else []
        if not configs:
            self.messagebox.showerror(NAME, _('Steam was not found on this PC (or nobody has signed in to it yet).'))
            return
        if FROZEN:
            exe, options = Path(sys.executable), '--play'
        else:
            pythonw = Path(sys.executable).with_name('pythonw.exe')
            exe, options = (pythonw if pythonw.exists() else Path(sys.executable)), f'"{Path(__file__).resolve()}" --play'
        self.collect()
        restart = False
        if bbport_steam.steam_running():
            if not self.messagebox.askyesno(NAME, _('Steam has to close while the game is added; it starts '
                                                    'again afterwards. Close Steam now?')):
                return
            subprocess.Popen([str(steam / 'steam.exe'), '-shutdown'], creationflags=NO_WINDOW)
            for _i in range(60):
                time.sleep(0.5)
                if not bbport_steam.steam_running():
                    break
            else:
                self.messagebox.showerror(NAME, _('Steam did not close. Close it yourself and try again.'))
                return
            time.sleep(1)
            restart = True
        title = (self.info or {}).get('title') or NAME
        try:
            for config in configs:
                bbport_steam.add_shortcut(config / 'shortcuts.vdf', title, str(exe), str(PORT_DIR), str(exe), options)
        except (OSError, ValueError) as error:
            self.messagebox.showerror(NAME, _('Could not add the game to Steam: {}').format(error))
            return
        if restart:
            os.startfile('steam://open/games')
        self.messagebox.showinfo(NAME, _('The game is in your Steam library. It starts with the settings '
                                         'saved in this launcher.'))

    def save_settings(self):
        try:
            self.collect()
        except OSError:  # a locked settings file: the window keeps working
            pass

    def close(self):
        try:
            self.collect()
        except Exception:  # never keep the window open over a settings problem
            pass
        # Closed by hand while the game runs: main() keeps this process reading the game's pipe
        # (read_output, last_run.log) until the game exits. Without a reader the scripts' next
        # print failed and a game switch or in-game restart never started (the close_on_play case,
        # reviews 2026-11-01 / 2026-11-04).
        self.closed = True
        self.root.destroy()

    def wait_for_game(self):
        """After the window closed: the reader thread to its end (the game and its successors exited)."""
        if self.reader and self.reader.is_alive():
            self.reader.join()


class GameJob:
    """A Windows job holding run.py and everything it starts (the game, an in-game restart), so Stop
    ends all of them."""

    def __init__(self, process):
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        self.handle = kernel32.CreateJobObjectW(None, None)
        if self.handle:
            kernel32.AssignProcessToJobObject(ctypes.c_void_p(self.handle), ctypes.c_void_p(int(process._handle)))

    def terminate(self):
        if self.handle:
            ctypes.windll.kernel32.TerminateJobObject(ctypes.c_void_p(self.handle), 1)

    def close(self):
        if self.handle:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None


def version_tuple(text):
    return tuple(int(number) for number in re.findall(r'\d+', text or ''))


def notes_dir():
    """The release notes this copy carries: notes/ in the package, docs/releases in a source tree."""
    for folder in (PORT_DIR / 'notes', PORT_DIR / 'docs' / 'releases'):
        if folder.is_dir():
            return folder
    return None


def release_notes(limit=5):
    """[(version, Markdown text)] of the newest release notes this copy carries, newest first."""
    folder = notes_dir()
    if not folder:
        return []
    found = sorted(((version_tuple(path.stem), path) for path in folder.glob('v*.md')
                    if 'DRAFT' not in path.name.upper()), reverse=True)
    notes = []
    for version, path in found[:limit]:
        try:
            notes.append(('.'.join(str(n) for n in version), path.read_text(encoding='utf-8')))
        except OSError:
            pass
    return notes


def latest_release():
    """(version, zip URL, page URL, release notes) of the newest GitHub release."""
    request = urllib.request.Request(RELEASES_API, headers={'Accept': 'application/vnd.github+json',
                                                            'User-Agent': 'ps4port-launcher'})
    with urllib.request.urlopen(request, timeout=15) as response:
        release = json.load(response)
    version = '.'.join(re.findall(r'\d+', release['tag_name']))
    url = next((asset['browser_download_url'] for asset in release.get('assets', [])
                if asset.get('name', '').lower().endswith('.zip')), None)
    return version, url, release.get('html_url') or RELEASES_PAGE, release.get('body') or ''


def install_update(target, wait_pid):
    """--install-update TARGET PID, run by the downloaded version from its temporary folder:
    waits for the old launcher to close, copies this version over TARGET (never the saves,
    settings or art) and starts it."""
    target = Path(target)
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x00100000, False, int(wait_pid))  # SYNCHRONIZE
    if handle:
        kernel.WaitForSingleObject(handle, 60000)
        kernel.CloseHandle(handle)
    ignore = shutil.ignore_patterns(*USER_FILES)
    for attempt in range(30):
        try:
            shutil.copytree(PORT_DIR, target, dirs_exist_ok=True, ignore=ignore)
            break
        except OSError:  # a file still in use: the old launcher is closing
            time.sleep(1)
    else:
        ctypes.windll.user32.MessageBoxW(None, _('Could not install the update. Download it from the '
                                                 'releases page.'), NAME, 0x10)
        webbrowser.open(RELEASES_PAGE)
        return 1
    subprocess.Popen([str(target / 'PS4Port.exe')], cwd=str(target))
    return 0


def log_header(settings):
    """The first lines of last_run.log: which build, from which folder, started which game (the first
    question about any report)."""
    try:
        commit = (PORT_DIR / 'commit.txt').read_text(encoding='utf-8').strip()
    except OSError:
        commit = ''
    build = f'{VERSION} ({commit})' if commit else VERSION
    saves = Path(settings.get('user_dir') or DATA_DIR / 'user')
    info = game_info(game_folder(settings))
    game = f"Game: {info['title']} ({info['id']} version {info['version']})" if info else 'Game: folder not found'
    return (f'Port: {NAME} {build} in {PORT_DIR}\n'
            f'Folders: saves {saves}, shader cache {DATA_DIR / "user" / "cache"}\n{game}\n')


def open_run_log(log_dir, keep=5):
    """last_run.log for a new run; the previous ones move to last_run.1.log ... last_run.<keep-1>.log
    (a restart after a problem no longer overwrites the log that shows it)."""
    log_dir.mkdir(parents=True, exist_ok=True)
    for n in range(keep - 1, 0, -1):
        older = log_dir / (f'last_run.{n - 1}.log' if n > 1 else 'last_run.log')
        try:
            if older.exists():
                older.replace(log_dir / f'last_run.{n}.log')
        except OSError:
            pass
    return open(log_dir / 'last_run.log', 'w', encoding='utf-8', buffering=1)


def play_without_window(settings):
    """--play: the game with the saved settings (shortcuts, Steam); output to the console when there is
    one and to <saves folder>/last_run.log."""
    attach_stdio()
    log_dir = Path(settings.get('user_dir') or DATA_DIR / 'user')
    with open_run_log(log_dir) as log:
        log.write(log_header(settings))
        process = subprocess.Popen(run_command(), cwd=PORT_DIR, env=game_environment(settings),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        for raw in iter(process.stdout.readline, b''):
            text = raw.decode('utf-8', errors='replace')
            log.write(text)
            try:
                sys.stdout.write(text)
            except (OSError, ValueError):
                pass
        return process.wait()


def main():
    args = sys.argv[1:]
    if args and args[0] in ('--run', '--script'):
        sys.exit(run_role(args))
    if args[:1] == ['--install-update'] and len(args) == 3:
        sys.exit(install_update(args[1], args[2]))
    if FROZEN and UPDATE_DIR not in PORT_DIR.parents:
        shutil.rmtree(UPDATE_DIR, ignore_errors=True)  # what a finished update left behind
    settings = load_settings()
    if '--play' in args and game_available(settings):
        sys.exit(play_without_window(settings))
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    root = tk.Tk()
    launcher = Launcher(root, tk, ttk, filedialog, messagebox)
    root.mainloop()
    launcher.wait_for_game()


if __name__ == '__main__':
    main()
