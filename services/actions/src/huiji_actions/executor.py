"""G3 sandbox execution (baseline path services/actions/src/huiji_actions/executor.py).

Real Windows execution on this host: every sandboxed command runs inside a
named AppContainer profile (no capabilities, so no network and no write access
outside explicitly ACL-granted directories) and inside a Job Object with an
active-process limit, a job memory limit and kill-on-job-close.

The executor also records sandbox attempts/receipts into the G1 ledger through
``huiji_ledger.G1Store``; receipts are never treated as proof that the world
changed -- independent readback lives in ``readback.py``.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from huiji_ledger.g1 import HUIJI_ID, G1Store

PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_RUNTIME_DIR = PROJECT_ROOT / ".local" / "g3" / "sandbox_runtime"
PROFILE_NAME = "HuijiG3.ActionSandbox"

CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x00000001
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
ERROR_ALREADY_EXISTS = 0x800700B7
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS = 1

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

HANDLE = wintypes.HANDLE
DWORD = wintypes.DWORD
BOOL = wintypes.BOOL
LPVOID = ctypes.c_void_p
SIZE_T = ctypes.c_size_t
PSID = ctypes.c_void_p


class SandboxError(RuntimeError):
    """Raised when the real sandbox cannot be created or a containment invariant fails."""


class ACTION_SANDBOX_UNAVAILABLE(SandboxError):
    pass


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", DWORD),
        ("dwY", DWORD),
        ("dwXSize", DWORD),
        ("dwYSize", DWORD),
        ("dwXCountChars", DWORD),
        ("dwYCountChars", DWORD),
        ("dwFillAttribute", DWORD),
        ("dwFlags", DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", HANDLE),
        ("hStdOutput", HANDLE),
        ("hStdError", HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", LPVOID)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", PSID),
        ("Capabilities", LPVOID),
        ("CapabilityCount", DWORD),
        ("Reserved", DWORD),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", HANDLE),
        ("hThread", HANDLE),
        ("dwProcessId", DWORD),
        ("dwThreadId", DWORD),
    ]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", DWORD), ("lpSecurityDescriptor", LPVOID), ("bInheritHandle", BOOL)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", DWORD),
        ("MinimumWorkingSetSize", SIZE_T),
        ("MaximumWorkingSetSize", SIZE_T),
        ("ActiveProcessLimit", DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", DWORD),
        ("SchedulingClass", DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", SIZE_T),
        ("JobMemoryLimit", SIZE_T),
        ("PeakProcessMemoryUsed", SIZE_T),
        ("PeakJobMemoryUsed", SIZE_T),
    ]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", DWORD),
        ("TotalProcesses", DWORD),
        ("ActiveProcesses", DWORD),
        ("TotalTerminatedProcesses", DWORD),
    ]


kernel32.CreatePipe.argtypes = [ctypes.POINTER(HANDLE), ctypes.POINTER(HANDLE), ctypes.POINTER(SECURITY_ATTRIBUTES), DWORD]
kernel32.CreatePipe.restype = BOOL
kernel32.SetHandleInformation.argtypes = [HANDLE, DWORD, DWORD]
kernel32.SetHandleInformation.restype = BOOL
kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CloseHandle.restype = BOOL
kernel32.CreateJobObjectW.argtypes = [LPVOID, wintypes.LPCWSTR]
kernel32.CreateJobObjectW.restype = HANDLE
kernel32.SetInformationJobObject.argtypes = [HANDLE, ctypes.c_int, LPVOID, DWORD]
kernel32.SetInformationJobObject.restype = BOOL
kernel32.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
kernel32.AssignProcessToJobObject.restype = BOOL
kernel32.ResumeThread.argtypes = [HANDLE]
kernel32.ResumeThread.restype = DWORD
kernel32.TerminateJobObject.argtypes = [HANDLE, ctypes.c_uint]
kernel32.TerminateJobObject.restype = BOOL
kernel32.WaitForSingleObject.argtypes = [HANDLE, DWORD]
kernel32.WaitForSingleObject.restype = DWORD
kernel32.GetExitCodeProcess.argtypes = [HANDLE, ctypes.POINTER(DWORD)]
kernel32.GetExitCodeProcess.restype = BOOL
kernel32.InitializeProcThreadAttributeList.argtypes = [LPVOID, DWORD, DWORD, ctypes.POINTER(SIZE_T)]
kernel32.InitializeProcThreadAttributeList.restype = BOOL
kernel32.UpdateProcThreadAttribute.argtypes = [LPVOID, DWORD, SIZE_T, LPVOID, SIZE_T, LPVOID, LPVOID]
kernel32.UpdateProcThreadAttribute.restype = BOOL
kernel32.DeleteProcThreadAttributeList.argtypes = [LPVOID]
kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, LPVOID, LPVOID, BOOL, DWORD, LPVOID, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)]
kernel32.CreateProcessW.restype = BOOL
kernel32.QueryInformationJobObject.argtypes = [HANDLE, ctypes.c_int, LPVOID, DWORD, ctypes.POINTER(DWORD)]
kernel32.QueryInformationJobObject.restype = BOOL
kernel32.LocalFree.argtypes = [LPVOID]
kernel32.LocalFree.restype = LPVOID
advapi32.ConvertSidToStringSidW.argtypes = [PSID, ctypes.POINTER(wintypes.LPWSTR)]
advapi32.ConvertSidToStringSidW.restype = BOOL
userenv.CreateAppContainerProfile.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, LPVOID, DWORD, ctypes.POINTER(PSID)]
userenv.CreateAppContainerProfile.restype = ctypes.c_long
userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(PSID)]
userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long


@dataclass
class SandboxProfile:
    name: str
    sid: int
    sid_string: str


def create_profile(name: str = PROFILE_NAME) -> SandboxProfile:
    """Create (or reuse) the real Windows AppContainer profile and derive its SID."""
    psid = PSID()
    hr = userenv.CreateAppContainerProfile(name, name, "Huiji G3 action sandbox", None, 0, ctypes.byref(psid))
    if hr != 0:
        if (hr & 0xFFFFFFFF) != ERROR_ALREADY_EXISTS:
            raise SandboxError(f"CreateAppContainerProfile failed hr=0x{hr & 0xFFFFFFFF:08x}")
        psid = PSID()
        hr2 = userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(psid))
        if hr2 != 0:
            raise SandboxError(f"DeriveAppContainerSidFromAppContainerName failed hr=0x{hr2 & 0xFFFFFFFF:08x}")
    text = wintypes.LPWSTR()
    if not advapi32.ConvertSidToStringSidW(psid, ctypes.byref(text)):
        raise SandboxError(f"ConvertSidToStringSidW failed err={ctypes.get_last_error()}")
    sid_string = str(text.value)
    kernel32.LocalFree(ctypes.cast(text, LPVOID))
    return SandboxProfile(name=name, sid=int(psid.value or 0), sid_string=sid_string)


def _winerror(message: str) -> OSError:
    return ctypes.WinError(ctypes.get_last_error(), message)


class SandboxProcess:
    """A running AppContainer + Job Object process with live pipes."""

    def __init__(self, executor: "SandboxExecutor", pi: PROCESS_INFORMATION, job: HANDLE, stdin_file, stdout_file, stderr_file, profile: SandboxProfile, argv: list[str]):
        self.executor = executor
        self._pi = pi
        self._job = job
        self.stdin = stdin_file
        self.stdout = stdout_file
        self.stderr = stderr_file
        self.profile = profile
        self.argv = list(argv)
        self.pid = int(pi.dwProcessId)
        self._closed = False
        self._exit_code: int | None = None
        self._stdout_buf = bytearray()
        self._stderr_buf = bytearray()
        self._stdout_threads: list[threading.Thread] = []
        self._peak_job_memory_mb: float | None = None
        self._total_processes: int | None = None
        self._active_processes: int | None = None
        self._timeout_triggered = False

    # -- raw wait/terminate -----------------------------------------------
    def poll(self) -> int | None:
        if self._exit_code is not None:
            return self._exit_code
        res = kernel32.WaitForSingleObject(self._pi.hProcess, 0)
        if res == WAIT_TIMEOUT:
            return None
        code = DWORD()
        if not kernel32.GetExitCodeProcess(self._pi.hProcess, ctypes.byref(code)):
            raise _winerror("GetExitCodeProcess failed")
        self._exit_code = int(code.value)
        return self._exit_code

    def wait_raw(self, timeout: float | None = None) -> int:
        if self._exit_code is not None:
            return self._exit_code
        if timeout is None:
            ms = 0xFFFFFFFF
        else:
            ms = max(1, int(timeout * 1000))
        res = kernel32.WaitForSingleObject(self._pi.hProcess, ms)
        if res == WAIT_TIMEOUT:
            raise TimeoutError(f"sandbox process pid={self.pid} did not exit within {timeout}s")
        if res != WAIT_OBJECT_0:
            raise _winerror(f"WaitForSingleObject failed res=0x{res:08x}")
        code = DWORD()
        if not kernel32.GetExitCodeProcess(self._pi.hProcess, ctypes.byref(code)):
            raise _winerror("GetExitCodeProcess failed")
        self._exit_code = int(code.value)
        return self._exit_code

    def kill(self) -> None:
        if self._job:
            kernel32.TerminateJobObject(self._job, 1)

    def _collect_thread(self, stream, target: bytearray) -> None:
        def run() -> None:
            try:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    target.extend(chunk)
            except Exception:
                pass
        th = threading.Thread(target=run, daemon=True)
        th.start()
        return th

    def _query_limits(self) -> None:
        try:
            ext = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            if kernel32.QueryInformationJobObject(self._job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(ext), ctypes.sizeof(ext), None):
                self._peak_job_memory_mb = round(ext.PeakJobMemoryUsed / (1024 * 1024), 3)
            acct = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
            if kernel32.QueryInformationJobObject(self._job, JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS, ctypes.byref(acct), ctypes.sizeof(acct), None):
                self._total_processes = int(acct.TotalProcesses)
                self._active_processes = int(acct.ActiveProcesses)
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for f in (self.stdin, self.stdout, self.stderr):
            try:
                if f is not None and not f.closed:
                    f.close()
            except Exception:
                pass
        if self._job:
            kernel32.CloseHandle(self._job)
            self._job = None
        if self._pi.hProcess:
            kernel32.CloseHandle(self._pi.hProcess)
        if self._pi.hThread:
            kernel32.CloseHandle(self._pi.hThread)

    def finish(self, stdin_bytes: bytes | None = None, timeout: float = 30.0) -> dict[str, Any]:
        """Write stdin, wait with timeout, kill the whole job on timeout, return receipt payload."""
        started = time.perf_counter()
        stdout_target = self._stdout_buf
        stderr_target = self._stderr_buf
        t_out = self._collect_thread(self.stdout, stdout_target)
        t_err = self._collect_thread(self.stderr, stderr_target)
        if stdin_bytes is not None:
            if self.stdin is not None and not self.stdin.closed:
                try:
                    self.stdin.write(stdin_bytes)
                except Exception:
                    pass
        try:
            if self.stdin is not None and not self.stdin.closed:
                self.stdin.close()
        except Exception:
            pass
        timed_out = False
        try:
            code = self.wait_raw(timeout)
        except TimeoutError:
            timed_out = True
            self._timeout_triggered = True
            self.kill()
            try:
                code = self.wait_raw(5.0)
            except Exception:
                code = None
        # EOF arrives once every handle in the job is gone.
        t_out.join(3.0)
        t_err.join(3.0)
        self._query_limits()
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        result = {
            "exit_code": code,
            "timed_out": timed_out,
            "duration_ms": duration_ms,
            "pid": self.pid,
            "stdout": stdout_target.decode("utf-8", errors="replace"),
            "stderr": stderr_target.decode("utf-8", errors="replace"),
            "sandbox": {
                "kind": "windows_appcontainer_job_object",
                "profile": self.profile.name,
                "appcontainer_sid": self.profile.sid_string,
                "capabilities": [],
                "network": "none",
                "job_memory_limit_bytes": self.executor.job_memory_limit_bytes,
                "active_process_limit": self.executor.active_process_limit,
                "peak_job_memory_mb": self._peak_job_memory_mb,
                "total_processes": self._total_processes,
                "active_processes_at_end": self._active_processes,
                "terminated_job_on_timeout": timed_out,
            },
        }
        self.close()
        return result


class SandboxExecutor:
    """Creates AppContainer processes inside Job Objects and returns real receipts."""

    def __init__(self, runtime_dir: str | os.PathLike[str] | None = None, *, profile_name: str = PROFILE_NAME, job_memory_limit_mb: int = 1024, active_process_limit: int = 8, python_timeout: float = 30.0):
        self.runtime_dir = Path(runtime_dir) if runtime_dir else DEFAULT_RUNTIME_DIR
        self.python_exe = self.runtime_dir / "python.exe"
        self.profile = create_profile(profile_name)
        self.job_memory_limit_bytes = int(job_memory_limit_mb) * 1024 * 1024
        self.active_process_limit = int(active_process_limit)
        self._acl_marker = self.runtime_dir / ".g3_acl_granted"
        self._granted_worlds: dict[str, str] = {}

    # -- ACL helpers -------------------------------------------------------
    def _icacls(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["icacls", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")

    def ensure_runtime_acl(self) -> None:
        """Grant the AppContainer SID read/execute on the isolated runtime copy."""
        if not self.python_exe.exists():
            raise ACTION_SANDBOX_UNAVAILABLE(f"sandbox runtime python not staged: {self.python_exe}")
        if self._acl_marker.exists() and self._acl_marker.read_text(encoding="utf-8").strip() == self.profile.sid_string:
            return
        proc = self._icacls(str(self.runtime_dir), "/grant", f"*{self.profile.sid_string}:(OI)(CI)RX", "/T", "/Q")
        if proc.returncode != 0:
            raise ACTION_SANDBOX_UNAVAILABLE(f"icacls runtime grant failed rc={proc.returncode}: {proc.stdout} {proc.stderr}")
        self._acl_marker.write_text(self.profile.sid_string, encoding="utf-8")

    def grant_read(self, path: str | os.PathLike[str]) -> None:
        target = Path(path)
        proc = self._icacls(str(target), "/grant", f"*{self.profile.sid_string}:(OI)(CI)RX", "/Q")
        if proc.returncode != 0:
            raise SandboxError(f"icacls read grant failed for {target} rc={proc.returncode}: {proc.stdout} {proc.stderr}")

    def grant_world(self, world_root: str | os.PathLike[str]) -> str:
        """Grant the AppContainer SID read/write/create on the world root (F)."""
        target = Path(world_root).resolve()
        target.mkdir(parents=True, exist_ok=True)
        proc = self._icacls(str(target), "/grant", f"*{self.profile.sid_string}:(OI)(CI)F", "/Q")
        if proc.returncode != 0:
            raise SandboxError(f"icacls world grant failed for {target} rc={proc.returncode}: {proc.stdout} {proc.stderr}")
        self._granted_worlds[str(target)] = self.profile.sid_string
        return str(target)

    # -- process creation --------------------------------------------------
    def spawn(self, argv: Sequence[str], *, cwd: str | os.PathLike[str], env: Mapping[str, str] | None = None) -> SandboxProcess:
        """Create a suspended process in the AppContainer + Job and resume it."""
        del env  # inherited environment only; custom env blocks were unreliable with AppContainer
        if not argv:
            raise SandboxError("empty argv")
        self.ensure_runtime_acl()
        stdin_r, stdin_w = HANDLE(), HANDLE()
        stdout_r, stdout_w = HANDLE(), HANDLE()
        stderr_r, stderr_w = HANDLE(), HANDLE()
        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.lpSecurityDescriptor = None
        sa.bInheritHandle = True
        handles_to_close: list[int] = []
        try:
            if not kernel32.CreatePipe(ctypes.byref(stdin_r), ctypes.byref(stdin_w), ctypes.byref(sa), 0):
                raise _winerror("CreatePipe stdin failed")
            if not kernel32.CreatePipe(ctypes.byref(stdout_r), ctypes.byref(stdout_w), ctypes.byref(sa), 0):
                raise _winerror("CreatePipe stdout failed")
            if not kernel32.CreatePipe(ctypes.byref(stderr_r), ctypes.byref(stderr_w), ctypes.byref(sa), 0):
                raise _winerror("CreatePipe stderr failed")
            stdin_r, stdin_w = int(stdin_r.value or 0), int(stdin_w.value or 0)
            stdout_r, stdout_w = int(stdout_r.value or 0), int(stdout_w.value or 0)
            stderr_r, stderr_w = int(stderr_r.value or 0), int(stderr_w.value or 0)
            # Only the child ends stay inheritable.
            for h in (stdin_w, stdout_r, stderr_r):
                if not kernel32.SetHandleInformation(h, HANDLE_FLAG_INHERIT, 0):
                    raise _winerror("SetHandleInformation failed")

            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput = stdin_r
            si.StartupInfo.hStdOutput = stdout_w
            si.StartupInfo.hStdError = stderr_w
            attr_size = SIZE_T(0)
            kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
            attr_buf = ctypes.create_string_buffer(attr_size.value)
            if not kernel32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(attr_size)):
                raise _winerror("InitializeProcThreadAttributeList failed")
            sec = SECURITY_CAPABILITIES()
            sec.AppContainerSid = PSID(self.profile.sid)
            sec.Capabilities = None
            sec.CapabilityCount = 0
            sec.Reserved = 0
            if not kernel32.UpdateProcThreadAttribute(attr_buf, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, ctypes.byref(sec), ctypes.sizeof(sec), None, None):
                raise _winerror("UpdateProcThreadAttribute failed")
            si.lpAttributeList = ctypes.cast(attr_buf, LPVOID)

            exe = str(argv[0])
            cmdline = subprocess.list2cmdline([str(a) for a in argv])
            cmd_buf = ctypes.create_unicode_buffer(cmdline)
            pi = PROCESS_INFORMATION()
            flags = EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW | CREATE_SUSPENDED
            ok = kernel32.CreateProcessW(exe, cmd_buf, None, None, True, flags, None, str(cwd), ctypes.byref(si), ctypes.byref(pi))
            kernel32.DeleteProcThreadAttributeList(attr_buf)
            if not ok:
                raise _winerror(f"CreateProcessW failed for {exe}")

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                kernel32.TerminateProcess(pi.hProcess, 1)
                raise _winerror("CreateJobObjectW failed")
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = (
                JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            info.BasicLimitInformation.ActiveProcessLimit = self.active_process_limit
            info.JobMemoryLimit = self.job_memory_limit_bytes
            if not kernel32.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info), ctypes.sizeof(info)):
                kernel32.TerminateProcess(pi.hProcess, 1)
                raise _winerror("SetInformationJobObject failed")
            if not kernel32.AssignProcessToJobObject(job, pi.hProcess):
                kernel32.TerminateProcess(pi.hProcess, 1)
                raise _winerror("AssignProcessToJobObject failed")
            if kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                kernel32.TerminateJobObject(job, 1)
                raise _winerror("ResumeThread failed")

            # Close child-side handles in the parent.
            for h in (stdin_r, stdout_w, stderr_w):
                kernel32.CloseHandle(h)
            handles_to_close = [stdin_w, stdout_r, stderr_r]
            fd_in = msvcrt.open_osfhandle(int(stdin_w), os.O_WRONLY | os.O_BINARY)
            fd_out = msvcrt.open_osfhandle(int(stdout_r), os.O_RDONLY | os.O_BINARY)
            fd_err = msvcrt.open_osfhandle(int(stderr_r), os.O_RDONLY | os.O_BINARY)
            stdin_file = os.fdopen(fd_in, "wb", buffering=0)
            stdout_file = os.fdopen(fd_out, "rb", buffering=0)
            stderr_file = os.fdopen(fd_err, "rb", buffering=0)
            return SandboxProcess(self, pi, job, stdin_file, stdout_file, stderr_file, self.profile, [str(a) for a in argv])
        except Exception:
            for h in handles_to_close:
                try:
                    kernel32.CloseHandle(h)
                except Exception:
                    pass
            for h in (stdin_r, stdin_w, stdout_r, stdout_w, stderr_r, stderr_w):
                try:
                    if h:
                        kernel32.CloseHandle(h)
                except Exception:
                    pass
            raise

    def run(self, argv: Sequence[str], *, cwd: str | os.PathLike[str], input_bytes: bytes | None = None, timeout: float = 30.0, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        proc = self.spawn(argv, cwd=cwd, env=env)
        return proc.finish(stdin_bytes=input_bytes, timeout=timeout)

    # -- convenience: run a python script inside the sandbox ----------------
    def run_python(self, script: str, args: Sequence[str] = (), *, cwd: str | os.PathLike[str], timeout: float = 30.0, input_bytes: bytes | None = None) -> dict[str, Any]:
        argv = [str(self.python_exe), "-I", "-c", script, *[str(a) for a in args]]
        return self.run(argv, cwd=cwd, input_bytes=input_bytes, timeout=timeout)

    def run_python_file(self, script_path: str | os.PathLike[str], args: Sequence[str] = (), *, cwd: str | os.PathLike[str], timeout: float = 30.0, input_bytes: bytes | None = None) -> dict[str, Any]:
        argv = [str(self.python_exe), "-I", str(script_path), *[str(a) for a in args]]
        return self.run(argv, cwd=cwd, input_bytes=input_bytes, timeout=timeout)


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _action_events(store: G1Store, action_id: str, event_type: str) -> list[dict[str, Any]]:
    return [e for e in store.list_events(aggregate_type="action") if e.get("aggregate_id") == str(action_id) and e.get("event_type") == event_type]


def execute_action(store: G1Store, adapter: Any, action_id: str, *, timeout: float | None = None) -> dict[str, Any]:
    """Record the attempt, execute through a real adapter and persist a g3.receipt.

    Idempotency: the attempt key is fixed per action. If a receipt already exists,
    or an attempt was recorded without a receipt (possible crash/unknown outcome),
    the adapter is NOT called again and the caller gets the existing facts back.
    """
    action = store.get_action(action_id)
    if action.get("subject_id") != HUIJI_ID:
        raise SandboxError(f"unexpected subject for action: {action.get('subject_id')}")
    existing_receipts = _action_events(store, str(action_id), "g3.receipt")
    if existing_receipts:
        event = existing_receipts[-1]
        return {
            "action": action,
            "attempt": dict(event["payload"].get("attempt") or {}),
            "attempt_event": None,
            "receipt": dict(event["payload"].get("receipt") or {}),
            "receipt_event": event,
            "raw_status": (event["payload"].get("receipt") or {}).get("raw_status"),
            "replayed": True,
            "executed": False,
        }
    attempt_result = store.record_action_attempt(
        action_id,
        adapter.name,
        external_ref=f"{adapter.name}:{action_id}",
        idempotency_key=f"g3:attempt:{action_id}",
    )
    if attempt_result.get("replayed"):
        return {
            "action": action,
            "attempt": attempt_result.get("attempt"),
            "attempt_event": attempt_result.get("event"),
            "receipt": None,
            "receipt_event": None,
            "raw_status": "attempt_without_receipt",
            "replayed": True,
            "executed": False,
        }
    attempt_no = attempt_result["attempt"].get("attempt_no", 1)
    try:
        raw = adapter.execute(action, timeout=timeout) if timeout is not None else adapter.execute(action)
    except Exception as exc:  # adapter could not produce raw execution facts
        received_at = _now_iso()
        receipt = {
            "receipt_id": "receipt-" + uuid.uuid4().hex,
            "attempt_id": f"{action_id}:attempt:{attempt_no}",
            "intent_id": str(action_id),
            "subject_id": action["subject_id"],
            "stage": "unknown",
            "received_at": received_at,
            "source": getattr(adapter, "name", "unknown"),
            "raw_status": "adapter_exception",
            "raw_payload_digest": None,
            "detail": f"{type(exc).__name__}: {exc}",
            "layer": "receipt",
        }
        payload = {
            "receipt_id": receipt["receipt_id"],
            "receipt": receipt,
            "attempt": {"error": type(exc).__name__, "message": str(exc), "exc_type": type(exc).__name__},
            "worker_result": None,
            "intent_id": str(action_id),
            "subject_id": action["subject_id"],
            "layer": "receipt",
        }
        event = store.write_event(
            "g3.receipt", payload, subject_id=action["subject_id"], aggregate_type="action", aggregate_id=str(action_id), idempotency_key=f"g3:receipt:{action_id}"
        )
        return {"action": action, "attempt": payload["attempt"], "attempt_event": attempt_result.get("event"), "receipt": receipt, "receipt_event": event, "raw_status": receipt["raw_status"], "replayed": False, "executed": True}
    received_at = _now_iso()
    receipt = {
        "receipt_id": "receipt-" + uuid.uuid4().hex,
        "attempt_id": f"{action_id}:attempt:{attempt_no}",
        "intent_id": str(action_id),
        "subject_id": action["subject_id"],
        "stage": raw.get("stage"),
        "received_at": received_at,
        "source": raw.get("source"),
        "adapter_version": raw.get("adapter_version"),
        "raw_status": raw.get("raw_status"),
        "raw_payload_digest": raw.get("raw_payload_digest"),
        "detail": raw.get("detail"),
        "layer": "receipt",
    }
    payload = {
        "receipt_id": receipt["receipt_id"],
        "receipt": receipt,
        "attempt": raw.get("attempt"),
        "worker_result": raw.get("worker_result"),
        "intent_id": str(action_id),
        "subject_id": action["subject_id"],
        "layer": "receipt",
    }
    event = store.write_event(
        "g3.receipt", payload, subject_id=action["subject_id"], aggregate_type="action", aggregate_id=str(action_id), idempotency_key=f"g3:receipt:{action_id}"
    )
    return {
        "action": action,
        "attempt": raw.get("attempt"),
        "attempt_event": attempt_result.get("event"),
        "receipt": receipt,
        "receipt_event": event,
        "raw_status": raw.get("raw_status"),
        "received_at": received_at,
        "replayed": False,
        "executed": True,
    }


__all__ = [
    "ACTION_SANDBOX_UNAVAILABLE",
    "DEFAULT_RUNTIME_DIR",
    "PROFILE_NAME",
    "PROJECT_ROOT",
    "SandboxError",
    "SandboxExecutor",
    "SandboxProcess",
    "SandboxProfile",
    "create_profile",
    "execute_action",
]
