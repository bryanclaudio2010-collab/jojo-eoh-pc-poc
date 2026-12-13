"""Build and run the audio tests without linking the game loader or Vulkan."""

import argparse
import os
import shlex
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "out" / "audio-tests"


def command(*args, env=None, timeout=90):
    subprocess.run(args, cwd=ROOT, env=env, check=True, timeout=timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="also test the default system output")
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    executable = OUTPUT / ("audio-test.exe" if os.name == "nt" else "audio-test")
    packages = subprocess.check_output(
        ["pkg-config", "--cflags", "--libs", "sdl3", "libavcodec", "libavutil"], text=True
    )
    flags = [flag for flag in shlex.split(packages) if flag != "-mwindows"]
    atrac_sources = sorted((ROOT / "third_party/LibAtrac9/C/src").glob("*.c"))
    if not atrac_sources:
        raise SystemExit("Initialize the LibAtrac9 submodule before running these tests.")
    compiler = shlex.split(os.environ.get("CC", "clang"))
    command(
        *compiler, "-std=c11", "-O2", "-g", "-pthread", "-I.", "-Isrc",
        "tests/test_audio.c", "src/runtime_audio.c", "src/runtime_audio_mixer.c",
        "src/runtime_audio_backend.c", "src/runtime_ajm.c", *(str(p.relative_to(ROOT)) for p in atrac_sources),
        *flags, "-lm", "-o", str(executable),
    )

    fixture = []
    if shutil.which("ffmpeg"):
        path = OUTPUT / "synthetic-tone.mp3"
        command(
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.12",
            "-ac", "2", "-c:a", "libmp3lame", "-write_xing", "0", "-id3v2_version", "0", str(path),
        )
        fixture.append(str(path))
    else:
        print("MP3 decoding case skipped because the ffmpeg executable is unavailable.", flush=True)

    env = os.environ.copy()
    env["SDL_AUDIO_DRIVER"] = "dummy"
    env["BB_SPEAKERS"] = "stereo"
    for option in ("BB_AUDIO", "BB_AUDIO_DUMP", "BB_AUDIO_STATS", "BB_AUDIO_TRACE"):
        env.pop(option, None)
    command(str(executable), *fixture, env=env, timeout=15)
    command(str(executable), "--backend", env=env, timeout=15)
    command(str(executable), "--recover", env=env, timeout=15)
    if args.native:
        env.pop("SDL_AUDIO_DRIVER")
        env.pop("BB_SPEAKERS")
        command(str(executable), "--backend", env=env, timeout=15)


if __name__ == "__main__":
    main()
