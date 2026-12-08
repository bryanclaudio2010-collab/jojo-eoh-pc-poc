#!/usr/bin/env python3
"""Run Eyes of Heaven with parallel frame-clock, event, network and render traces.

Only the EU 1.00 EBOOT used by docs/jojo/framerate.md is accepted: the guest
function ranges below are version-specific offsets, not virtual addresses.

Examples (PowerShell):
  python tools/jojo_framerate_trace.py run --game C:\\Games\\CUSA04909 --session work\\eoh-30
  python tools/jojo_framerate_trace.py run --game C:\\Games\\CUSA04909 --session work\\eoh-60 --interval 1
  python tools/jojo_framerate_trace.py run --game C:\\Games\\CUSA04909 --session work\\eoh-native60 --native60
  python tools/jojo_framerate_trace.py compare work\\eoh-30 work\\eoh-60
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
import time
import shutil
import stat


EBOOT_EU100_SHA256 = "faad64688f5ac9dd63c998e0db509ba8cb4e4d527fd7e389cbd3f259d4b4eac1"
STEADY_STATE_AFTER_S = 10.0
DEFAULT_PORT = Path(__file__).resolve().parents[1]
FRAME_RATE_RE = re.compile(
    r"Frame rate: (\d+) engine frames in ([\d.]+) s "
    r"\(([\d.]+) per second\), interval (\d+), at ([\d.]+) s"
)
VIDEOOUT_RE = re.compile(
    r"VideoOut timing: sceVideoOutWaitVblank calls=(\d+) \(\+(\d+)\), "
    r"sceVideoOutSubmitFlip calls=(\d+) \(\+(\d+)\), latest vblank=(\d+), handle=(-?\d+), "
    r"window=([\d.]+)s, wait_hz=([\d.]+), submit_hz=([\d.]+)"
)
FLIP_RE = re.compile(r"VideoOut flip: seq=(\d+) at=([\d.]+) s, handle=(-?\d+), buffer=(-?\d+)")
HEX_OR_ZERO = r"(?:0x[0-9a-fA-F]+|0)"
HOOK_RE = re.compile(
    r"Hook (0x[0-9a-fA-F]+): (\d+) calls \(\+(\d+), last "
    rf"rdi ({HEX_OR_ZERO}) rsi ({HEX_OR_ZERO}) rdx ({HEX_OR_ZERO}) "
    rf"rcx ({HEX_OR_ZERO}) r8 ({HEX_OR_ZERO}) r15 ({HEX_OR_ZERO})\)"
)
HOOK_RANGES = (
    # Keep the exact frame/task entry points below out of these ranges so the
    # probes do not patch the same prologue twice.
    (0x00CA1900, 0x00CA192F, "task-list callback helpers"),
    (0x00CA1950, 0x00CA198F, "task-list callback helpers"),
    (0x00CA19A0, 0x00CA19FF, "task-list callback helpers"),
    (0x00CA4000, 0x00CA4CDF, "frame-system / vblank thread / task step"),
    (0x00CA4CF0, 0x00CA7FFF, "frame-system / vblank thread / task step"),
    (0x00CB8500, 0x00CB88FF, "frames-per-second and frame-duration helpers"),
    (0x00CD6400, 0x00CD64FF, "clock-backed performance-meter helper"),
    (0x00CE4000, 0x00CE401F, "scheduler task-queue helpers"),
    (0x00CE4030, 0x00CE40FF, "scheduler task-queue helpers"),
    (0x009E2E00, 0x009E31FF, "game performance meter and adjacent callers"),
)
EXACT_HOOKS = {
    0x00CA18B0: "task callback phase (+0x08 virtual slot)",
    0x00CA1940: "task callback phase (+0x18 virtual slot)",
    0x00CA1990: "task-list phase/buffer transition",
    0x00CA4CE0: "nucc frame step entry",
    0x00CE4020: "scheduler task-queue adapter",
    0x00CFAEB0: "nested task callback helper on the virtual slot +0x08 path",
    0x00CFB010: "nested task callback helper on the virtual slot +0x18 path",
    0x010FAEB0: "runtime-observed vtable target at slot +0x08; callback role not classified",
    0x010FB010: "runtime-observed vtable target at slot +0x18; callback role not classified",
}
EXACT_HOOK_LENGTHS = {
    # Verified on the EU 1.00 EBOOT: 3+1+3-byte instructions and one 5-byte XOR immediate.
    0x010FAEB0: 7,
    0x010FB010: 5,
}
KNOWN_OFFSETS = {
    **EXACT_HOOKS,
    0x00CA4670: "frame interval assignment",
    0x00CA77B0: "numm VSyncCallbackThread entry",
    0x00CA7805: "sceVideoOutWaitVblank call-site anchor (aggregate logged by HLE)",
    0x00CA782D: "vblank event-flag signal call-site anchor (logged by EVF trace)",
    0x00CB8630: "microseconds-per-frame helper",
    0x00CB8660: "frames-per-second helper",
    0x00CB8690: "microseconds-per-frame helper",
    0x00CD64D0: "sceRtcGetCurrentTick helper used by the performance meter",
    0x00CE4040: "generic task-list merge helper",
    0x009E2E40: "game performance meter",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def directory_sha256(root: Path) -> dict[str, str]:
    """Hash a save template without following links or changing its contents."""
    if not root.is_dir():
        raise ValueError(f"Expected a save-template directory: {root}")
    files: dict[str, str] = {}
    for item in sorted(root.rglob("*")):
        attributes = getattr(item.lstat(), "st_file_attributes", 0)
        if item.is_symlink() or attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise ValueError(f"Save template contains a link or reparse point: {item}")
        if item.is_file():
            files[item.relative_to(root).as_posix()] = sha256(item)
    return files


def hook_spec(callback_target_trace: bool = False) -> str:
    ranges = [f"0x{start:x}-0x{end:x}" for start, end, _ in HOOK_RANGES]
    exact = [f"0x{offset:x}:{EXACT_HOOK_LENGTHS.get(offset, 6)}" for offset in EXACT_HOOKS
             if callback_target_trace or offset not in (0x010FAEB0, 0x010FB010)]
    return ",".join(ranges + exact)


def session_paths(session: Path) -> dict[str, Path]:
    return {
        "game": session / "game.log",
        "timing": session / "timing.log",
        "frames": session / "frame-rate.csv",
        "hooks": session / "guest-calls.csv",
        "event_flags": session / "event-flags.log",
        "network": session / "network.log",
        "dialogs": session / "dialogs.log",
        "controller": session / "controller.log",
        "render": session / "gpu-render.log",
        "gpu_trace": session / "gpu-frame-trace.csv",
        "hook_dump": session / "hook-object-dump.bin",
        "task_lists": session / "task-callbacks.csv",
        "task_lists_external": session / "task-callbacks-external.csv",
        "task_monitor_log": session / "task-monitor.log",
        "input_timeline_log": session / "input-timeline.log",
        "flips": session / "videoout-flips.csv",
        "manifest": session / "manifest.json",
        "summary": session / "summary.json",
    }


def category_for(line: str) -> tuple[str, ...]:
    lower = line.lower()
    categories: list[str] = []
    if ("frame rate:" in lower or "videoout timing:" in lower or line.startswith("VideoOut flip:")
            or line.startswith(("Hooks at ", "Hook ", "Frame trace:"))):
        categories.append("timing")
    if line.startswith("EVF ") or "runtime: event flags" in lower:
        categories.append("event_flags")
    if "np trace:" in lower or "netctl" in lower or "sce_np" in lower:
        categories.append("network")
    if "dialog" in lower:
        categories.append("dialogs")
    if "gamepad" in lower or "runtime: pad " in lower or "pad replay" in lower:
        categories.append("controller")
    if line.startswith(("Window:", "Output resolution:", "VideoOut:", "VideoOut timing:", "Upscaler:")):
        categories.append("render")
    return tuple(categories)


class LogCollector:
    """Tee child output into one full log and independent evidence streams."""

    def __init__(self, paths: dict[str, Path]):
        self.paths = paths
        self.files = {
            name: path.open("w", encoding="utf-8", errors="replace", newline="")
            for name, path in paths.items()
            if name in {"timing", "event_flags", "network", "dialogs", "controller", "render"}
        }
        self.lock = threading.Lock()

    def write(self, line: str) -> None:
        with self.lock:
            game = self.paths["game"]
            # game.log is owned by the process stdout stream; the sidecars are tee'd here.
            for category in category_for(line):
                self.files[category].write(line)
                self.files[category].flush()

    def close(self) -> None:
        for file in self.files.values():
            file.close()


def pump_stdout(stream, game_log: Path, collector: LogCollector, presenter_ready: threading.Event | None = None) -> None:
    with game_log.open("w", encoding="utf-8", errors="replace", newline="") as full_log:
        for line in iter(stream.readline, ""):
            full_log.write(line)
            full_log.flush()
            collector.write(line)
            if presenter_ready is not None and "GPU: window and Vulkan presenter ready" in line:
                presenter_ready.set()


def load_input_timeline(path: Path) -> list[dict]:
    """Validate timed BB_PAD_FILE updates, relative to the presenter-ready log marker."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list) or not events:
        raise ValueError("input timeline must be a JSON object with a non-empty events array")
    allowed = re.compile(r"^[A-Za-z0-9_.=+ -]*$")
    result: list[dict] = []
    previous = -1.0
    for index, event in enumerate(events):
        if not isinstance(event, dict) or not isinstance(event.get("at_s"), (int, float)):
            raise ValueError(f"timeline event {index} needs numeric at_s and string tokens")
        at_s = float(event["at_s"])
        tokens = event.get("tokens")
        if at_s < 0 or at_s < previous or not isinstance(tokens, str) or not allowed.fullmatch(tokens):
            raise ValueError(f"invalid or unsorted input timeline event {index}")
        if len(tokens) > 160:
            raise ValueError(f"timeline event {index} token list exceeds 160 characters")
        result.append({"at_s": at_s, "tokens": tokens, "label": str(event.get("label", ""))})
        previous = at_s
    if result[-1]["tokens"]:
        raise ValueError("the final timeline event must release all scripted buttons with empty tokens")
    return result


def run_input_timeline(events: list[dict], pad_control: Path, log_path: Path,
                       presenter_ready: threading.Event, process: subprocess.Popen) -> None:
    """Write timed pad states only after the game has initialized its window and presenter."""
    with log_path.open("w", encoding="utf-8", newline="") as log:
        if not presenter_ready.wait(timeout=180):
            log.write(json.dumps({"status": "presenter-ready marker not seen"}) + "\n")
            return
        start = time.monotonic()
        for event in events:
            delay = start + event["at_s"] - time.monotonic()
            while delay > 0 and process.poll() is None:
                time.sleep(min(0.1, delay))
                delay = start + event["at_s"] - time.monotonic()
            if process.poll() is not None:
                log.write(json.dumps({"status": "game exited before event", "event": event}) + "\n")
                break
            temp = pad_control.with_suffix(pad_control.suffix + ".tmp")
            temp.write_text(event["tokens"] + "\n", encoding="ascii")
            os.replace(temp, pad_control)
            log.write(json.dumps({"scheduled_at_s": event["at_s"], "sent_at_s": round(time.monotonic() - start, 3),
                                  "tokens": event["tokens"], "label": event["label"]}, ensure_ascii=False) + "\n")
            log.flush()
        if process.poll() is None:
            temp = pad_control.with_suffix(pad_control.suffix + ".tmp")
            temp.write_text("\n", encoding="ascii")
            os.replace(temp, pad_control)


def kill_process_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False)
    else:
        process.kill()


def parse_logs(paths: dict[str, Path], exit_code: int | None, timed_out: bool) -> dict:
    log = paths["game"].read_text(encoding="utf-8", errors="replace") if paths["game"].is_file() else ""
    sidecar_names = ("timing", "event_flags", "network", "dialogs", "controller", "render")
    sidecars = {name: paths[name].open("w", encoding="utf-8", errors="replace", newline="")
                for name in sidecar_names}
    try:
        for line in log.splitlines(keepends=True):
            for category in category_for(line):
                sidecars[category].write(line)
    finally:
        for file in sidecars.values():
            file.close()

    frame_rows = []
    videoout_rows = []
    flip_rows = []
    hook_totals: dict[str, dict] = {}
    current_hook_time = ""
    for line in log.splitlines():
        if line.startswith("Hooks at "):
            current_hook_time = line.removeprefix("Hooks at ").strip()
        match = FRAME_RATE_RE.search(line)
        if match:
            frames, seconds, rate, interval, at_s = match.groups()
            frame_rows.append({
                "frames": int(frames), "window_s": float(seconds), "rate_hz": float(rate),
                "interval": int(interval), "end_s": float(at_s),
            })
        match = VIDEOOUT_RE.search(line)
        if match:
            waits, wait_delta, submits, submit_delta, latest, handle, window_s, wait_hz, submit_hz = match.groups()
            videoout_rows.append({
                "vblank_calls": int(waits), "vblank_delta": int(wait_delta),
                "submit_flip_calls": int(submits), "submit_flip_delta": int(submit_delta),
                "latest_vblank": int(latest), "handle": int(handle),
                "window_s": float(window_s), "vblank_hz": float(wait_hz), "submit_flip_hz": float(submit_hz),
            })
        match = FLIP_RE.search(line)
        if match:
            sequence, at_s, handle, buffer_index = match.groups()
            flip_rows.append({"sequence": int(sequence), "at_s": float(at_s),
                              "handle": int(handle), "buffer_index": int(buffer_index)})
        match = HOOK_RE.search(line)
        if match:
            address, total, delta, rdi, rsi, rdx, rcx, r8, r15 = match.groups()
            offset = int(address, 16)
            hook_totals[address.lower()] = {
                "offset": address.lower(), "role": KNOWN_OFFSETS.get(offset, "covered function entry"),
                "total_calls": int(total), "last_delta": int(delta), "last_report_at": current_hook_time,
                "last_args": {"rdi": rdi, "rsi": rsi, "rdx": rdx, "rcx": rcx, "r8": r8, "r15": r15},
            }

    with paths["frames"].open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=("frames", "window_s", "rate_hz", "interval", "end_s"))
        writer.writeheader()
        writer.writerows(frame_rows)
    with paths["hooks"].open("w", encoding="utf-8", newline="") as out:
        fields = ("offset", "role", "total_calls", "last_delta", "last_report_at", "rdi", "rsi", "rdx", "rcx", "r8", "r15")
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        for entry in sorted(hook_totals.values(), key=lambda item: int(item["offset"], 16)):
            row = {key: entry[key] for key in fields if key in entry}
            row.update(entry["last_args"])
            writer.writerow(row)
    with paths["flips"].open("w", encoding="utf-8", newline="") as out:
        fields = ("sequence", "at_s", "delta_s", "instant_hz", "handle", "buffer_index")
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        previous_at = None
        for entry in flip_rows:
            delta = entry["at_s"] - previous_at if previous_at is not None else None
            row = {**entry, "delta_s": round(delta, 6) if delta is not None else "",
                   "instant_hz": round(1.0 / delta, 3) if delta is not None and delta > 0 else ""}
            writer.writerow(row)
            previous_at = entry["at_s"]

    rates = [item["rate_hz"] for item in frame_rows]
    steady_rates = [item["rate_hz"] for item in frame_rows if item["end_s"] >= STEADY_STATE_AFTER_S]
    measured_rates = steady_rates or rates
    net_lines = paths["network"].read_text(encoding="utf-8", errors="replace").splitlines()
    dialog_lines = paths["dialogs"].read_text(encoding="utf-8", errors="replace").splitlines()
    pad_lines = paths["controller"].read_text(encoding="utf-8", errors="replace").splitlines()
    render_lines = paths["render"].read_text(encoding="utf-8", errors="replace").splitlines()
    task_list_path = paths["task_lists_external"] if paths["task_lists_external"].is_file() else paths["task_lists"]
    task_list_lines = task_list_path.read_text(encoding="utf-8", errors="replace").splitlines() \
        if task_list_path.is_file() else []
    summary = {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "frame_rate_samples": frame_rows,
        "videoout_timing_samples": videoout_rows,
        "videoout_flip_trace_count": len(flip_rows),
        "videoout_flip_trace_file_exists": paths["flips"].is_file(),
        "steady_state_after_s": STEADY_STATE_AFTER_S,
        "steady_state_frame_samples": len(steady_rates),
        "all_sample_median_engine_hz": round(statistics.median(rates), 3) if rates else None,
        "median_engine_hz": round(statistics.median(measured_rates), 3) if measured_rates else None,
        "median_vblank_hz": round(statistics.median([item["vblank_hz"] for item in videoout_rows]), 3) if videoout_rows else None,
        "median_submit_flip_hz": round(statistics.median([item["submit_flip_hz"] for item in videoout_rows]), 3) if videoout_rows else None,
        "engine_intervals_seen": sorted({item["interval"] for item in frame_rows}),
        "guest_hook_functions_seen": len(hook_totals),
        "guest_hook_totals": sorted(hook_totals.values(), key=lambda item: int(item["offset"], 16)),
        "event_flag_lines": sum(1 for line in log.splitlines() if line.startswith("EVF ")),
        "np_calls": [line for line in net_lines if "np trace:" in line.lower()],
        "netctl_lines": [line for line in net_lines if "netctl" in line.lower()],
        "dialog_lines": dialog_lines,
        "gamepad_detected": any("gamepad connected:" in line.lower() for line in pad_lines),
        "display_lines": [line for line in render_lines if line.startswith("Window:")],
        "output_resolution_lines": [line for line in render_lines if line.startswith("Output resolution:")],
        "gpu_frame_trace_written": any(re.search(r"Frame trace: \d+ events written", line)
                                       for line in log.splitlines()),
        "gpu_frame_trace_event_count": next((int(match.group(1)) for line in log.splitlines()
                                             if (match := re.search(r"Frame trace: (\d+) events written", line))), None),
        "gpu_frame_trace_file_exists": paths["gpu_trace"].is_file(),
        "task_list_trace_file_exists": paths["task_lists"].is_file() or paths["task_lists_external"].is_file(),
        "task_list_external_trace_file_exists": paths["task_lists_external"].is_file(),
        "task_list_snapshots": sum(line.startswith("list,") for line in task_list_lines),
        "task_callback_rows": sum(line.startswith("task,") for line in task_list_lines),
    }
    paths["summary"].write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def run(args) -> int:
    port = args.port.resolve()
    game = args.game.resolve()
    probe = args.probe.resolve() if args.probe else port / "out" / "bb-probe.exe"
    session = args.session.resolve()
    if not (port / "run.py").is_file():
        raise ValueError(f"No run.py in port directory: {port}")
    if not probe.is_file():
        raise ValueError(f"No bb-probe.exe found: {probe}; build it first")
    if not (game / "eboot.bin").is_file():
        raise ValueError(f"No eboot.bin in game directory: {game}")
    if game == session or game.is_relative_to(session) or session.is_relative_to(game):
        raise ValueError("The isolated session directory and original game dump must be separate")
    if not 1 <= args.timeout <= 3600:
        raise ValueError("--timeout must be between 1 and 3600 seconds")
    if not 0 <= args.render_trace_seconds <= 3600:
        raise ValueError("--render-trace-seconds must be between 0 and 3600")
    if args.dump_hook_offset is not None and not 32 <= args.dump_hook_bytes <= 8192:
        raise ValueError("--dump-hook-bytes must be between 32 and 8192")
    if args.dump_hook_offset is not None and args.dump_hook_offset not in EXACT_HOOKS:
        raise ValueError("--dump-hook-offset must name a known exact task hook")
    if args.dump_hook_offset in (0x010FAEB0, 0x010FB010) and not args.callback_target_trace:
        raise ValueError("--dump-hook-offset at a vtable target also requires --callback-target-trace")
    save_template = args.save_template.resolve() if args.save_template else None
    if save_template and (save_template == session or save_template.is_relative_to(session)
                          or session.is_relative_to(save_template)):
        raise ValueError("The save template and isolated session must be separate")
    save_hashes = directory_sha256(save_template) if save_template else None
    timeline_path = args.input_timeline.resolve() if args.input_timeline else None
    timeline_events = load_input_timeline(timeline_path) if timeline_path else None
    eboot_hash = sha256(game / "eboot.bin")
    if eboot_hash.lower() != EBOOT_EU100_SHA256:
        raise ValueError(
            f"Unsupported EBOOT SHA256 {eboot_hash}; this trace map only matches EU 1.00 "
            f"({EBOOT_EU100_SHA256})."
        )
    session.mkdir(parents=True, exist_ok=False)
    for name in ("data", "user", "gpu-user", "gpu-cache"):
        (session / name).mkdir()
    if save_template:
        shutil.copytree(save_template, session / "user", dirs_exist_ok=True)
        if directory_sha256(session / "user") != save_hashes:
            raise ValueError("The isolated save copy does not match the selected template")
    pad_control = session / "pad-control.txt"
    if args.pad_control or timeline_events is not None:
        pad_control.write_text("\n", encoding="ascii")
    paths = session_paths(session)
    manifest = {
        "game_title_id": "CUSA04909",
        "game_version": "EU 1.00",
        "eboot_sha256": eboot_hash,
        "port": str(port),
        "probe": str(probe),
        "interval_override": args.interval,
        "expected_cadence": ("native EoH timing patch enabled (60 engine steps/s; game-speed evidence recorded separately)"
                             if args.native60 else "native/default (30 FPS)" if args.interval == 0
                             else f"{60 / args.interval:g} Hz engine steps (diagnostic)"),
        "native_60_patch": args.native60,
        "hook_ranges": [{"start": hex(start), "end": hex(end), "purpose": purpose}
                        for start, end, purpose in HOOK_RANGES],
        "exact_hooks": {hex(offset): purpose for offset, purpose in EXACT_HOOKS.items()
                        if args.callback_target_trace or offset not in (0x010FAEB0, 0x010FB010)},
        "known_offsets": {hex(offset): purpose for offset, purpose in KNOWN_OFFSETS.items()},
        "isolated_save_directory": str(session / "user"),
        "save_template": str(save_template) if save_template else None,
        "save_template_sha256": save_hashes,
        "scripted_pad_control": str(pad_control) if args.pad_control else None,
        "network": "offline/default emulator setting; NetCtl state is traced at debug level",
        "monitor": f"{args.display} display, selected by BB_WINDOW_DISPLAY={args.display}",
        "gpu_trace_delay_seconds": args.render_trace_seconds,
        "gpu_trace_flip_count": args.render_trace_flips,
        "frame_generation": "off",
        "hook_dump_offset": hex(args.dump_hook_offset) if args.dump_hook_offset is not None else None,
        "hook_dump_before": args.dump_hook_before if args.dump_hook_offset is not None else 0,
        "hook_dump_bytes": args.dump_hook_bytes if args.dump_hook_offset is not None else 0,
        "task_list_trace": "external read-only process-memory sampler" if args.task_list_trace else None,
        "input_timeline": str(timeline_path) if timeline_path else None,
        "input_timeline_trigger": "GPU: window and Vulkan presenter ready" if timeline_path else None,
        "input_timeline_events": timeline_events,
        "callback_target_trace": args.callback_target_trace,
    }
    paths["manifest"].write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    paths["gpu_trace"].parent.mkdir(parents=True, exist_ok=True)

    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("BB_")}
    env.update({
        "BB_GAME_DIR": str(game), "BB_PROBE": str(probe), "BB_DATA_DIR": str(session / "data"),
        "BB_USER_DIR": str(session / "user"), "BB_GPU_USER_DIR": str(session / "gpu-user"),
        "BB_GPU_CACHE_DIR": str(session / "gpu-cache"), "BB_WINDOW_DISPLAY": args.display,
        "BB_RAISE_WINDOW": "1", "BB_VBLANK_HZ": "60", "BB_FRAME_GEN": "off",
        "BB_JOJO_FRAME_LOG": "1", "BB_JOJO_VSYNC_INTERVAL": str(args.interval),
        "BB_JOJO_NATIVE60": "1" if args.native60 else "0",
        "BB_GUEST_HOOKS": "" if args.native60 else hook_spec(args.callback_target_trace),
        "BB_EVF_TRACE": "1", "BB_NP_TRACE": "1",
        "BB_JOJO_TIMING_TRACE": "1",
        "BB_GPU_LOG": args.gpu_log, "BB_60FPS_DIAG": "0", "BB_TIMEOUT": "0",
        "BB_MOUSE_DEBUG": "1" if args.menu_debug else "0",
        "BB_FRAME_TRACE": str(args.render_trace_seconds if args.render_trace_seconds > 0 else -1),
        # The upstream trace defaults to 30 flips; shorter runs finish before the test timeout
        # and keep the CSV small enough to inspect without perturbing the emulator for long.
        "BB_FRAME_TRACE_FLIPS": str(args.render_trace_flips),
        "BB_FRAME_TRACE_FILE": str(paths["gpu_trace"]),
        "BB_PAD_RECORD": str(session / "controller.pad"),
    })
    if args.pad_control or timeline_events is not None:
        env["BB_PAD_FILE"] = str(pad_control)
    if args.dump_hook_offset is not None:
        env["BB_HOOK_DUMP"] = f"{args.dump_hook_offset:#x}:{args.dump_hook_bytes}:{paths['hook_dump']}"
        if args.dump_hook_before:
            env["BB_HOOK_DUMP_BEFORE"] = str(args.dump_hook_before)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    command = [sys.executable, "-u", str(port / "run.py")]
    print(f"Session: {session}", flush=True)
    mode = "native 60 FPS patch" if args.native60 else f"interval override={args.interval}"
    print(f"EoH timing trace on {args.display} display; {mode}; timeout={args.timeout}s", flush=True)
    print("Use the connected XInput controller normally; this session has isolated saves.", flush=True)

    collector = LogCollector(paths)
    presenter_ready = threading.Event()
    process = subprocess.Popen(
        command, cwd=session, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        bufsize=1, creationflags=creationflags,
    )
    reader = threading.Thread(target=pump_stdout,
                              args=(process.stdout, paths["game"], collector, presenter_ready), daemon=True)
    reader.start()
    input_driver = None
    if timeline_events is not None:
        input_driver = threading.Thread(
            target=run_input_timeline,
            args=(timeline_events, pad_control, paths["input_timeline_log"], presenter_ready, process),
            name="eoh-input-timeline", daemon=True,
        )
        input_driver.start()
    task_monitor = None
    task_monitor_log = None
    if args.task_list_trace:
        if os.name != "nt":
            kill_process_tree(process)
            raise ValueError("--task-list-trace currently requires Windows ReadProcessMemory")
        task_monitor_log = paths["task_monitor_log"].open("w", encoding="utf-8", errors="replace")
        task_monitor = subprocess.Popen(
            [sys.executable, str(port / "tools" / "jojo_task_callback_monitor.py"),
             "--parent-pid", str(process.pid), "--log", str(paths["game"]),
             "--output", str(paths["task_lists_external"]), "--duration", str(args.timeout + 15)],
            cwd=port, stdin=subprocess.DEVNULL, stdout=task_monitor_log, stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
    deadline = time.monotonic() + args.timeout
    timed_out = False
    try:
        while process.poll() is None:
            if time.monotonic() >= deadline:
                timed_out = True
                kill_process_tree(process)
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        kill_process_tree(process)
    try:
        exit_code = process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        exit_code = process.wait(timeout=10)
    reader.join(timeout=10)
    if input_driver is not None:
        input_driver.join(timeout=5)
    collector.close()
    if task_monitor is not None:
        try:
            task_monitor.wait(timeout=8)
        except subprocess.TimeoutExpired:
            task_monitor.terminate()
            task_monitor.wait(timeout=5)
        if task_monitor_log is not None:
            task_monitor_log.close()
    if reader.is_alive():
        raise RuntimeError("Timed out while collecting the game log")
    summary = parse_logs(paths, exit_code, timed_out)
    print(json.dumps({
        "exit_code": exit_code,
        "timed_out": timed_out,
        "median_engine_hz": summary["median_engine_hz"],
        "gamepad_detected": summary["gamepad_detected"],
        "np_calls": len(summary["np_calls"]),
        "dialog_lines": len(summary["dialog_lines"]),
        "guest_hook_functions_seen": summary["guest_hook_functions_seen"],
        "summary": str(paths["summary"]),
    }, indent=2), flush=True)
    return 0 if exit_code == 0 else 1


def compare(args) -> int:
    left, right = (path.resolve() for path in args.sessions)
    summaries = []
    for session in (left, right):
        summary_path = session / "summary.json"
        if not summary_path.is_file():
            raise ValueError(f"No trace summary found: {summary_path}")
        summaries.append(json.loads(summary_path.read_text(encoding="utf-8")))
    baseline, candidate = summaries
    base_hz, candidate_hz = baseline.get("median_engine_hz"), candidate.get("median_engine_hz")
    ratio = round(candidate_hz / base_hz, 3) if base_hz and candidate_hz else None

    def calls_per_step(summary: dict) -> dict[str, float | None]:
        hooks = {item["offset"]: item["total_calls"] for item in summary.get("guest_hook_totals", [])}
        steps = hooks.get("0xca4ce0", 0)
        if not steps:
            return {}
        offsets = (0x00CA18B0, 0x00CA1940, 0x00CA1990)
        return {hex(offset): round(hooks[hex(offset)] / steps, 3)
                for offset in offsets if hex(offset) in hooks}

    report = {
        "baseline_session": str(left), "candidate_session": str(right),
        "baseline_median_engine_hz": base_hz, "candidate_median_engine_hz": candidate_hz,
        "engine_step_rate_ratio": ratio,
        "baseline_median_vblank_hz": baseline.get("median_vblank_hz"),
        "candidate_median_vblank_hz": candidate.get("median_vblank_hz"),
        "baseline_median_submit_flip_hz": baseline.get("median_submit_flip_hz"),
        "candidate_median_submit_flip_hz": candidate.get("median_submit_flip_hz"),
        "baseline_intervals": baseline.get("engine_intervals_seen", []),
        "candidate_intervals": candidate.get("engine_intervals_seen", []),
        "baseline_scheduler_calls_per_engine_step": calls_per_step(baseline),
        "candidate_scheduler_calls_per_engine_step": calls_per_step(candidate),
        "baseline_np_calls": len(baseline.get("np_calls", [])),
        "candidate_np_calls": len(candidate.get("np_calls", [])),
        "baseline_dialog_calls": len(baseline.get("dialog_lines", [])),
        "candidate_dialog_calls": len(candidate.get("dialog_lines", [])),
        "note": "A doubled engine step rate is a speed comparison, not evidence of time-correct 60 FPS. See docs/jojo/framerate.md.",
    }
    output = args.output.resolve() if args.output else right / "comparison.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"Comparison written to {output}")
    return 0


def analyze(args) -> int:
    session = args.session.resolve()
    paths = session_paths(session)
    if not paths["game"].is_file():
        raise ValueError(f"No game.log in trace session: {session}")
    summary = parse_logs(paths, args.exit_code, args.timed_out)
    print(json.dumps({
        "median_engine_hz": summary["median_engine_hz"],
        "engine_intervals_seen": summary["engine_intervals_seen"],
        "guest_hook_functions_seen": summary["guest_hook_functions_seen"],
        "gamepad_detected": summary["gamepad_detected"],
        "np_calls": len(summary["np_calls"]),
        "netctl_calls": len(summary["netctl_lines"]),
        "dialog_calls": len(summary["dialog_lines"]),
        "gpu_frame_trace_file_exists": summary["gpu_frame_trace_file_exists"],
        "summary": str(paths["summary"]),
    }, indent=2), flush=True)
    return 0


def positive_flip_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 120") from error
    if not 1 <= count <= 120:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 120")
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="run one live instrumented test on a selected display")
    run_parser.add_argument("--game", type=Path, required=True, help="CUSA04909 EU 1.00 game folder")
    run_parser.add_argument("--session", type=Path, required=True, help="new isolated output/save folder")
    run_parser.add_argument("--display", choices=("primary", "acer"), default="primary",
                            help="display for the game window (default: primary)")
    run_parser.add_argument("--port", type=Path, default=DEFAULT_PORT, help="port checkout containing run.py")
    run_parser.add_argument("--probe", type=Path, help="bb-probe.exe; defaults to <port>/out/bb-probe.exe")
    run_parser.add_argument("--interval", type=int, choices=(0, 1, 2, 3, 4), default=0,
                            help="0 keeps the game's default; 1 is experimental 60-step/s diagnosis")
    run_parser.add_argument("--native60", action="store_true",
                            help="enable the EU 1.00 native 60 FPS simulation-timing patch; disables guest-call probes")
    run_parser.add_argument("--timeout", type=int, default=180, help="host timeout in seconds (default: 180)")
    run_parser.add_argument("--render-trace-seconds", type=float, default=10,
                            help="start the GPU trace after this many seconds; 0 disables it")
    run_parser.add_argument("--render-trace-flips", type=positive_flip_count, default=5,
                            help="number of guest flips to include in the GPU timeline (default: 5)")
    run_parser.add_argument("--gpu-log", choices=("trace", "debug", "info", "warning", "error"), default="warning")
    run_parser.add_argument("--dump-hook-offset", type=lambda value: int(value, 0),
                            help="sample a known scheduler/task object from this guest entry hook")
    run_parser.add_argument("--dump-hook-bytes", type=int, default=256,
                            help="bytes sampled every 50 ms when --dump-hook-offset is set (32..8192)")
    run_parser.add_argument("--dump-hook-before", type=int, default=0,
                            help="subtract this signed byte offset from the hooked rdi before sampling; negative values sample after rdi")
    run_parser.add_argument("--callback-target-trace", action="store_true",
                            help="instrument the two dynamic vtable targets; experimental diagnostic hooks")
    run_parser.add_argument("--task-list-trace", action="store_true",
                            help="sample EoH task lists with an external read-only process-memory monitor")
    run_parser.add_argument("--save-template", type=Path,
                            help="copy a previous isolated save into this session and verify its hashes")
    run_parser.add_argument("--pad-control", action="store_true",
                            help="create a live BB_PAD_FILE in the session for scripted menu/gamepad input")
    run_parser.add_argument("--input-timeline", type=Path,
                            help="JSON timed BB_PAD_FILE states, triggered by the window/presenter-ready log marker")
    run_parser.add_argument("--menu-debug", action="store_true",
                            help="log menu cursor detection and selection while diagnosing scripted pad input")
    run_parser.set_defaults(func=run)

    compare_parser = subparsers.add_parser("compare", help="compare default cadence and interval-1 sessions")
    compare_parser.add_argument("sessions", type=Path, nargs=2, metavar=("BASELINE", "CANDIDATE"))
    compare_parser.add_argument("--output", type=Path, help="optional comparison JSON path")
    compare_parser.set_defaults(func=compare)

    analyze_parser = subparsers.add_parser("analyze", help="rebuild CSV sidecars and summary from an existing game.log")
    analyze_parser.add_argument("session", type=Path)
    analyze_parser.add_argument("--exit-code", type=int)
    analyze_parser.add_argument("--timed-out", action="store_true")
    analyze_parser.set_defaults(func=analyze)
    args = parser.parse_args()
    try:
        if args.command == "run" and args.native60 and args.interval != 0:
            raise ValueError("--native60 requires --interval 0; the native patch sets its own game cadence")
        return args.func(args)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
