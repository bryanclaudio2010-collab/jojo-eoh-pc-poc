#!/usr/bin/env python3
"""Read Eyes of Heaven's task vectors from a running bb-probe.exe process.

This is an external, read-only companion to jojo_framerate_trace.py. It avoids
adding a sampler thread to the emulated game process. The root task-system
pointer is recovered from the existing 0xca18b0 guest-entry log line, then the
two vector buffers and their virtual callback targets are sampled with
ReadProcessMemory.

Example (PowerShell, while jojo_framerate_trace.py run is active):
  $pid = (Get-Process bb-probe | Select-Object -First 1 -ExpandProperty Id)
  python tools\\jojo_task_callback_monitor.py --pid $pid `
    --log work\\eoh-30\\game.log --output work\\eoh-30\\task-callbacks-external.csv
"""
from __future__ import annotations

import argparse
import csv
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import struct
import sys
import time


ROOT_RE = re.compile(r"Hook 0xca18b0: .*?last rdi (0x[0-9a-fA-F]+|0)(?:\s|$)")
MAX_TASKS = 4096
PROCESS_VM_READ = 0x0010
SYNCHRONIZE = 0x00100000
TH32CS_SNAPPROCESS = 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


def find_probe_child(parent_pid: int) -> int | None:
    """Find bb-probe.exe launched directly by the trace runner's run.py child."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    invalid = ctypes.c_void_p(-1).value
    if not snapshot or snapshot == invalid:
        return None
    try:
        item = PROCESSENTRY32W()
        item.dwSize = ctypes.sizeof(item)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(item)):
            return None
        while True:
            if item.th32ParentProcessID == parent_pid and item.szExeFile.lower() == "bb-probe.exe":
                return int(item.th32ProcessID)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(item)):
                break
        return None
    finally:
        kernel32.CloseHandle(snapshot)


class RemoteReader:
    def __init__(self, pid: int):
        if os.name != "nt":
            raise RuntimeError("This monitor currently uses Windows ReadProcessMemory")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.ReadProcessMemory.argtypes = (
            wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
            ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        )
        kernel32.ReadProcessMemory.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel32 = kernel32
        self.handle = kernel32.OpenProcess(PROCESS_VM_READ | SYNCHRONIZE, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error(), f"OpenProcess({pid}) failed")

    def close(self) -> None:
        if self.handle:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None

    def alive(self) -> bool:
        return bool(self.handle) and self.kernel32.WaitForSingleObject(self.handle, 0) != 0

    def read(self, address: int, size: int) -> bytes:
        if address < 0x10000 or address > 0xFFFFFFFFFFFFFFFF - size:
            raise ValueError(f"invalid remote address {address:#x}")
        buffer = ctypes.create_string_buffer(size)
        copied = ctypes.c_size_t()
        ok = self.kernel32.ReadProcessMemory(
            self.handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(copied)
        )
        if not ok or copied.value != size:
            raise ctypes.WinError(ctypes.get_last_error(), f"ReadProcessMemory({address:#x}, {size}) failed")
        return buffer.raw

    def u64(self, address: int) -> int:
        return struct.unpack("<Q", self.read(address, 8))[0]

    def u32(self, address: int) -> int:
        return struct.unpack("<I", self.read(address, 4))[0]


def sample(reader: RemoteReader, root: int) -> tuple[int, list[dict[str, int]]]:
    active = reader.u32(root + 0x58)
    if active > 1:
        raise ValueError(f"unexpected active task-list index {active}")
    rows: list[dict[str, int]] = []
    for buffer in range(2):
        descriptor = root + 0x10 + buffer * 0x20
        begin, end = struct.unpack("<QQ", reader.read(descriptor, 16))
        if end < begin or (end - begin) % 8:
            raise ValueError(f"corrupt task-vector bounds for buffer {buffer}: {begin:#x}..{end:#x}")
        count = (end - begin) // 8
        if count > MAX_TASKS:
            raise ValueError(f"implausible task count {count} in buffer {buffer}")
        for index in range(count):
            entry = begin + index * 8
            wrapper = reader.u64(entry)
            dispatch = reader.u64(wrapper)
            vtable = reader.u64(dispatch)
            rows.append({
                "buffer": buffer,
                "count": count,
                "entry": entry,
                "wrapper": wrapper,
                "dispatch": dispatch,
                "vtable": vtable,
                "slot08": reader.u64(vtable + 0x08),
                "slot18": reader.u64(vtable + 0x18),
                "payload": reader.u64(wrapper + 0x10),
            })
    return active, rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--pid", type=int, help="bb-probe.exe process ID")
    target_group.add_argument("--parent-pid", type=int,
                              help="find bb-probe.exe launched directly by this trace-runner process")
    parser.add_argument("--log", type=Path, required=True, help="live game.log from jojo_framerate_trace.py")
    parser.add_argument("--output", type=Path, required=True, help="CSV destination")
    parser.add_argument("--interval", type=float, default=0.25, help="sampling period in seconds")
    parser.add_argument("--duration", type=float, default=240, help="maximum run time in seconds")
    parser.add_argument("--heartbeat", type=float, default=5, help="repeat stable inventories at this interval")
    args = parser.parse_args()
    if args.interval <= 0 or args.duration <= 0 or args.heartbeat <= 0:
        parser.error("--interval, --duration and --heartbeat must be positive")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    reader = None
    pid = args.pid
    start = time.monotonic()
    root = None
    previous: dict[int, tuple] = {}
    previous_active = None
    last_heartbeat = 0.0
    args.log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.log.open("r", encoding="utf-8", errors="replace") as log, \
             args.output.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=(
                "record", "time_s", "root", "active_index", "buffer", "count",
                "entry", "wrapper", "dispatch", "vtable", "slot08", "slot18", "payload", "status",
            ))
            writer.writeheader()
            print(f"Monitoring task vectors; waiting for bb-probe.exe and the task-system root in {args.log}", flush=True)
            while time.monotonic() - start < args.duration:
                elapsed = time.monotonic() - start
                if reader is None:
                    if pid is None and args.parent_pid is not None:
                        pid = find_probe_child(args.parent_pid)
                    if pid is not None:
                        try:
                            reader = RemoteReader(pid)
                            print(f"Attached read-only sampler to PID {pid}", flush=True)
                        except OSError as error:
                            writer.writerow({"record": "attach_error", "time_s": f"{elapsed:.3f}",
                                             "status": str(error)})
                            output.flush()
                            pid = None if args.parent_pid is not None else args.pid
                elif not reader.alive():
                    print(f"Process {pid} exited", flush=True)
                    reader.close()
                    reader = None
                    root = None
                    previous.clear()
                    previous_active = None
                    last_heartbeat = 0.0
                    if args.parent_pid is None:
                        break
                    pid = None
                while True:
                    line = log.readline()
                    if not line:
                        break
                    match = ROOT_RE.search(line)
                    if match and match.group(1) != "0":
                        root = int(match.group(1), 16)
                if root is not None and reader is not None:
                    try:
                        active, rows = sample(reader, root)
                        if active != previous_active:
                            writer.writerow({"record": "active", "time_s": f"{elapsed:.3f}",
                                             "root": hex(root), "active_index": active})
                            previous_active = active
                        for buffer in range(2):
                            inventory = tuple(tuple(row[key] for key in (
                                "entry", "wrapper", "dispatch", "vtable", "slot08", "slot18", "payload"
                            )) for row in rows if row["buffer"] == buffer)
                            if inventory != previous.get(buffer) or elapsed - last_heartbeat >= args.heartbeat:
                                count = sum(row["buffer"] == buffer for row in rows)
                                writer.writerow({"record": "list", "time_s": f"{elapsed:.3f}",
                                                 "root": hex(root), "active_index": active,
                                                 "buffer": buffer, "count": count})
                                for row in rows:
                                    if row["buffer"] == buffer:
                                        writer.writerow({"record": "task", "time_s": f"{elapsed:.3f}",
                                            "root": hex(root), "active_index": active,
                                            **{key: hex(row[key]) if key not in ("buffer", "count") else row[key]
                                               for key in row}})
                                previous[buffer] = inventory
                                output.flush()
                        if elapsed - last_heartbeat >= args.heartbeat:
                            last_heartbeat = elapsed
                    except (OSError, ValueError) as error:
                        writer.writerow({"record": "read_error", "time_s": f"{elapsed:.3f}",
                                         "root": hex(root), "status": str(error)})
                        output.flush()
                time.sleep(args.interval)
    finally:
        if reader is not None:
            reader.close()
    print(f"Wrote {args.output}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
