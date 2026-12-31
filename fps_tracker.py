"""True Windows 10 FPS & 1% Low via ETW (DXGI / D3D9 / DxgKrnl), plus CPU, RAM, and GPU."""

from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from typing import Deque, Dict, Optional, Tuple

import psutil


@dataclass(frozen=True)
class MetricsSnapshot:
    fps: float = 0.0
    one_percent_low: float = 0.0
    cpu_percent: float = 0.0
    ram_percent: float = 0.0
    gpu_percent: Optional[float] = None
    etw_active: bool = False


# ---------------------------------------------------------------------------
# Win32 ETW Real-Time Present Probe (DXGI + D3D9 + DxgKrnl)
# ---------------------------------------------------------------------------

EVENT_TRACE_CONTROL_STOP = 1
WNODE_FLAG_TRACED_GUID = 0x00020000
EVENT_TRACE_REAL_TIME_MODE = 0x00000100
EVENT_CONTROL_CODE_ENABLE_PROVIDER = 1
TRACE_LEVEL_INFORMATION = 4
PROCESS_TRACE_MODE_REAL_TIME = 0x00000100
PROCESS_TRACE_MODE_EVENT_RECORD = 0x10000000
INVALID_PROCESSTRACE_HANDLE = (1 << 64) - 1 if ctypes.sizeof(ctypes.c_void_p) == 8 else (1 << 32) - 1

ERROR_SUCCESS = 0
ERROR_ALREADY_EXISTS = 183

# ETW Provider GUIDs (same providers used by PresentMon / Xbox Game Bar)
GUID_DXGI_STR = "CA11C036-0102-4A2D-A6AD-F03CFED5D3C9"      # DirectX 10 / 11 / 12 / UWP
GUID_D3D9_STR = "783ACA0A-790E-4D7F-8451-AA850511C6B9"      # DirectX 9
GUID_DXGKRNL_STR = "802EC45A-1E99-4B83-9920-87C98277BA9D"   # Kernel Present (OpenGL / Vulkan / all)

DXGI_PRESENT_EVENTS = frozenset((42, 55))   # Present_Start, PresentMultiplaneOverlay_Start
D3D9_PRESENT_EVENTS = frozenset((1,))       # Present_Start
DXGKRNL_PRESENT_EVENTS = frozenset((184,))  # Present_Info


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, guid_str: str) -> "_GUID":
        u = uuid.UUID(guid_str)
        data4 = (ctypes.c_ubyte * 8)(*u.bytes[8:16])
        return cls(u.time_low, u.time_mid, u.time_hi_version, data4)

    def to_key(self) -> Tuple[int, int, int]:
        return (self.Data1, self.Data2, self.Data3)


_KEY_DXGI = _GUID.from_str(GUID_DXGI_STR).to_key()
_KEY_D3D9 = _GUID.from_str(GUID_D3D9_STR).to_key()
_KEY_DXGKRNL = _GUID.from_str(GUID_DXGKRNL_STR).to_key()


class _WNODE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", ctypes.c_uint32),
        ("ProviderId", ctypes.c_uint32),
        ("HistoricalContext", ctypes.c_uint64),
        ("TimeStamp", ctypes.c_int64),
        ("Guid", _GUID),
        ("ClientContext", ctypes.c_uint32),
        ("Flags", ctypes.c_uint32),
    ]


class _EVENT_TRACE_PROPERTIES(ctypes.Structure):
    _fields_ = [
        ("Wnode", _WNODE_HEADER),
        ("BufferSize", ctypes.c_uint32),
        ("MinimumBuffers", ctypes.c_uint32),
        ("MaximumBuffers", ctypes.c_uint32),
        ("MaximumFileSize", ctypes.c_uint32),
        ("LogFileMode", ctypes.c_uint32),
        ("FlushTimer", ctypes.c_uint32),
        ("EnableFlags", ctypes.c_uint32),
        ("AgeLimit", ctypes.c_int32),
        ("NumberOfBuffers", ctypes.c_uint32),
        ("FreeBuffers", ctypes.c_uint32),
        ("EventsLost", ctypes.c_uint32),
        ("BuffersWritten", ctypes.c_uint32),
        ("LogBuffersLost", ctypes.c_uint32),
        ("RealTimeBuffersLost", ctypes.c_uint32),
        ("LoggerThreadId", ctypes.c_void_p),
        ("LogFileNameOffset", ctypes.c_uint32),
        ("LoggerNameOffset", ctypes.c_uint32),
    ]


class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [
        ("wYear", ctypes.c_uint16),
        ("wMonth", ctypes.c_uint16),
        ("wDayOfWeek", ctypes.c_uint16),
        ("wDay", ctypes.c_uint16),
        ("wHour", ctypes.c_uint16),
        ("wMinute", ctypes.c_uint16),
        ("wSecond", ctypes.c_uint16),
        ("wMilliseconds", ctypes.c_uint16),
    ]


class _TIME_ZONE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Bias", ctypes.c_int32),
        ("StandardName", ctypes.c_uint16 * 32),
        ("StandardDate", _SYSTEMTIME),
        ("StandardBias", ctypes.c_int32),
        ("DaylightName", ctypes.c_uint16 * 32),
        ("DaylightDate", _SYSTEMTIME),
        ("DaylightBias", ctypes.c_int32),
    ]


class _EVENT_TRACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint16),
        ("FieldTypeFlags", ctypes.c_uint16),
        ("Version", ctypes.c_uint32),
        ("ThreadId", ctypes.c_uint32),
        ("ProcessId", ctypes.c_uint32),
        ("TimeStamp", ctypes.c_int64),
        ("Guid", _GUID),
        ("KernelTime", ctypes.c_uint32),
        ("UserTime", ctypes.c_uint32),
    ]


class _EVENT_TRACE(ctypes.Structure):
    _fields_ = [
        ("Header", _EVENT_TRACE_HEADER),
        ("InstanceId", ctypes.c_uint32),
        ("ParentInstanceId", ctypes.c_uint32),
        ("ParentGuid", _GUID),
        ("MofData", ctypes.c_void_p),
        ("MofLength", ctypes.c_uint32),
        ("ClientContext", ctypes.c_uint32),
    ]


class _TRACE_LOGFILE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", ctypes.c_uint32),
        ("Version", ctypes.c_uint32),
        ("ProviderVersion", ctypes.c_uint32),
        ("NumberOfProcessors", ctypes.c_uint32),
        ("EndTime", ctypes.c_int64),
        ("TimerResolution", ctypes.c_uint32),
        ("MaximumFileSize", ctypes.c_uint32),
        ("LogFileMode", ctypes.c_uint32),
        ("BuffersWritten", ctypes.c_uint32),
        ("LogInstanceGuid", _GUID),
        ("LoggerName", ctypes.c_void_p),
        ("LogFileName", ctypes.c_void_p),
        ("TimeZone", _TIME_ZONE_INFORMATION),
        ("BootTime", ctypes.c_int64),
        ("PerfFreq", ctypes.c_int64),
        ("StartTime", ctypes.c_int64),
        ("ReservedFlags", ctypes.c_uint32),
        ("BuffersLost", ctypes.c_uint32),
    ]


class _EVENT_TRACE_LOGFILEW(ctypes.Structure):
    _fields_ = [
        ("LogFileName", ctypes.c_void_p),
        ("LoggerName", ctypes.c_void_p),
        ("CurrentTime", ctypes.c_int64),
        ("BuffersRead", ctypes.c_uint32),
        ("ProcessTraceMode", ctypes.c_uint32),
        ("CurrentEvent", _EVENT_TRACE),
        ("LogfileHeader", _TRACE_LOGFILE_HEADER),
        ("BufferCallback", ctypes.c_void_p),
        ("BufferSize", ctypes.c_uint32),
        ("Filled", ctypes.c_uint32),
        ("EventsLost", ctypes.c_uint32),
        ("EventRecordCallback", ctypes.c_void_p),
        ("IsKernelTrace", ctypes.c_uint32),
        ("Context", ctypes.c_void_p),
    ]


class _EVENT_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("Id", ctypes.c_uint16),
        ("Version", ctypes.c_ubyte),
        ("Channel", ctypes.c_ubyte),
        ("Level", ctypes.c_ubyte),
        ("Opcode", ctypes.c_ubyte),
        ("Task", ctypes.c_uint16),
        ("Keyword", ctypes.c_uint64),
    ]


class _EVENT_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint16),
        ("HeaderType", ctypes.c_uint16),
        ("Flags", ctypes.c_uint16),
        ("EventProperty", ctypes.c_uint16),
        ("ThreadId", ctypes.c_uint32),
        ("ProcessId", ctypes.c_uint32),
        ("TimeStamp", ctypes.c_int64),
        ("ProviderId", _GUID),
        ("EventDescriptor", _EVENT_DESCRIPTOR),
        ("ProcessorTime", ctypes.c_uint64),
        ("ActivityId", _GUID),
    ]


class _ETW_BUFFER_CONTEXT(ctypes.Structure):
    _fields_ = [
        ("ProcessorNumber", ctypes.c_ubyte),
        ("Alignment", ctypes.c_ubyte),
        ("LoggerId", ctypes.c_uint16),
    ]


class _EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("EventHeader", _EVENT_HEADER),
        ("BufferContext", _ETW_BUFFER_CONTEXT),
        ("ExtendedDataCount", ctypes.c_uint16),
        ("UserDataLength", ctypes.c_uint16),
        ("ExtendedData", ctypes.c_void_p),
        ("UserData", ctypes.c_void_p),
        ("UserContext", ctypes.c_void_p),
    ]


_EVENT_RECORD_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.POINTER(_EVENT_RECORD))
_BUFFER_CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.POINTER(_EVENT_TRACE_LOGFILEW))


def _get_foreground_pid(user32) -> int:
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except OSError:
        return 0


class _EtwFpsProbe:
    """Real-time Windows ETW frame-present counter (accurate for DX9/10/11/12, Vulkan, OpenGL)."""

    SESSION_NAME = "NeonFPS_ETW_Session"
    FPS_WINDOW_SEC = 1.0
    LOW_WINDOW_SEC = 5.0
    STALE_PID_SEC = 6.0

    def __init__(self) -> None:
        self._available = False
        self._stop_requested = False
        self._session_handle = ctypes.c_uint64(0)
        self._trace_handle = ctypes.c_uint64(INVALID_PROCESSTRACE_HANDLE)
        self._self_pid = os.getpid()
        self._dwm_pid = self._find_dwm_pid()

        self._lock = threading.Lock()
        # Separate deques per PID so DXGI/D3D9 and DxgKrnl never double-count the same frame
        self._dxgi_ts: Dict[int, Deque[float]] = {}
        self._krl_ts: Dict[int, Deque[float]] = {}

        self._advapi32 = None
        self._user32 = None
        self._qpc_freq = 0.0
        self._thread: Optional[threading.Thread] = None

        # Keep callback references alive for the lifetime of the trace
        self._event_cb = _EVENT_RECORD_CALLBACK(self._on_event_record)
        self._buffer_cb = _BUFFER_CALLBACK(self._on_buffer)
        self._logger_name_buf = ctypes.create_unicode_buffer(self.SESSION_NAME)

        self._start_session()

    @staticmethod
    def _find_dwm_pid() -> int:
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if (proc.info.get("name") or "").lower() == "dwm.exe":
                    return int(proc.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return -1

    @property
    def available(self) -> bool:
        return self._available

    def _build_properties_buffer(self):
        name_bytes = (self.SESSION_NAME + "\0").encode("utf-16-le")
        props_size = ctypes.sizeof(_EVENT_TRACE_PROPERTIES)
        total_size = props_size + len(name_bytes) + 64
        buf = (ctypes.c_ubyte * total_size)()
        props = ctypes.cast(buf, ctypes.POINTER(_EVENT_TRACE_PROPERTIES)).contents
        props.Wnode.BufferSize = total_size
        props.Wnode.Flags = WNODE_FLAG_TRACED_GUID
        props.Wnode.ClientContext = 1  # QPC high-resolution timestamps
        props.LogFileMode = EVENT_TRACE_REAL_TIME_MODE
        props.BufferSize = 64          # 64 KB per buffer
        props.MinimumBuffers = 4
        props.MaximumBuffers = 16
        props.FlushTimer = 1           # Flush every 1s minimum so low-FPS apps still update
        props.LoggerNameOffset = props_size
        ctypes.memmove(ctypes.addressof(buf) + props_size, name_bytes, len(name_bytes))
        return buf, props

    def _start_session(self) -> None:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            freq = ctypes.c_int64(0)
            if not kernel32.QueryPerformanceFrequency(ctypes.byref(freq)) or freq.value <= 0:
                return
            self._qpc_freq = float(freq.value)

            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._user32.GetForegroundWindow.restype = wintypes.HWND
            self._user32.GetWindowThreadProcessId.argtypes = [
                wintypes.HWND,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            self._user32.GetWindowThreadProcessId.restype = ctypes.c_uint32

            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            advapi32.StartTraceW.argtypes = [
                ctypes.POINTER(ctypes.c_uint64),
                wintypes.LPCWSTR,
                ctypes.c_void_p,
            ]
            advapi32.StartTraceW.restype = ctypes.c_uint32

            advapi32.ControlTraceW.argtypes = [
                ctypes.c_uint64,
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            advapi32.ControlTraceW.restype = ctypes.c_uint32

            advapi32.EnableTraceEx2.argtypes = [
                ctypes.c_uint64,
                ctypes.POINTER(_GUID),
                ctypes.c_uint32,
                ctypes.c_ubyte,
                ctypes.c_uint64,
                ctypes.c_uint64,
                ctypes.c_uint32,
                ctypes.c_void_p,
            ]
            advapi32.EnableTraceEx2.restype = ctypes.c_uint32

            advapi32.OpenTraceW.argtypes = [ctypes.POINTER(_EVENT_TRACE_LOGFILEW)]
            advapi32.OpenTraceW.restype = ctypes.c_uint64

            advapi32.ProcessTrace.argtypes = [
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            advapi32.ProcessTrace.restype = ctypes.c_uint32

            advapi32.CloseTrace.argtypes = [ctypes.c_uint64]
            advapi32.CloseTrace.restype = ctypes.c_uint32

            self._advapi32 = advapi32

            # Clean up any orphaned session from a previous crash
            stop_buf, _ = self._build_properties_buffer()
            advapi32.ControlTraceW(0, self.SESSION_NAME, ctypes.byref(stop_buf), EVENT_TRACE_CONTROL_STOP)

            start_buf, _ = self._build_properties_buffer()
            status = advapi32.StartTraceW(
                ctypes.byref(self._session_handle),
                self.SESSION_NAME,
                ctypes.byref(start_buf),
            )
            if status != ERROR_SUCCESS:
                return

            # Enable DXGI, D3D9, and DxgKrnl (Base keyword 0x1 only -> minimal overhead)
            providers = [
                (_GUID.from_str(GUID_DXGI_STR), 0xFFFFFFFFFFFFFFFF),
                (_GUID.from_str(GUID_D3D9_STR), 0xFFFFFFFFFFFFFFFF),
                (_GUID.from_str(GUID_DXGKRNL_STR), 0x1),
            ]
            enabled_any = False
            for guid, keyword in providers:
                rc = advapi32.EnableTraceEx2(
                    self._session_handle,
                    ctypes.byref(guid),
                    EVENT_CONTROL_CODE_ENABLE_PROVIDER,
                    TRACE_LEVEL_INFORMATION,
                    keyword,
                    0,
                    0,
                    None,
                )
                if rc == ERROR_SUCCESS:
                    enabled_any = True

            if not enabled_any:
                self._stop_control_session()
                return

            self._logfile = _EVENT_TRACE_LOGFILEW()
            self._logfile.LoggerName = ctypes.cast(self._logger_name_buf, ctypes.c_void_p).value
            self._logfile.ProcessTraceMode = (
                PROCESS_TRACE_MODE_REAL_TIME | PROCESS_TRACE_MODE_EVENT_RECORD
            )
            self._logfile.EventRecordCallback = ctypes.cast(self._event_cb, ctypes.c_void_p).value
            self._logfile.BufferCallback = ctypes.cast(self._buffer_cb, ctypes.c_void_p).value

            handle = advapi32.OpenTraceW(ctypes.byref(self._logfile))
            if handle == INVALID_PROCESSTRACE_HANDLE:
                self._stop_control_session()
                return

            self._trace_handle = ctypes.c_uint64(handle)
            self._available = True

            self._thread = threading.Thread(
                target=self._process_loop,
                name="NeonFPS-ETW",
                daemon=True,
            )
            self._thread.start()
        except OSError:
            self._available = False

    def _process_loop(self) -> None:
        if self._advapi32 is None:
            return
        handles = (ctypes.c_uint64 * 1)(self._trace_handle.value)
        self._advapi32.ProcessTrace(handles, 1, None, None)

    def _on_buffer(self, _logfile_ptr) -> int:
        return 0 if self._stop_requested else 1

    def _on_event_record(self, record_ptr) -> None:
        if self._stop_requested or not record_ptr:
            return
        header = record_ptr.contents.EventHeader
        pid = int(header.ProcessId)
        if pid <= 4 or pid == self._self_pid:
            return

        event_id = int(header.EventDescriptor.Id)
        pkey = (header.ProviderId.Data1, header.ProviderId.Data2, header.ProviderId.Data3)

        is_dxgi = (pkey == _KEY_DXGI and event_id in DXGI_PRESENT_EVENTS) or (
            pkey == _KEY_D3D9 and event_id in D3D9_PRESENT_EVENTS
        )
        is_krl = pkey == _KEY_DXGKRNL and event_id in DXGKRNL_PRESENT_EVENTS

        if not (is_dxgi or is_krl):
            return

        ts_sec = float(header.TimeStamp) / self._qpc_freq
        with self._lock:
            store = self._dxgi_ts if is_dxgi else self._krl_ts
            dq = store.get(pid)
            if dq is None:
                dq = deque(maxlen=1500)
                store[pid] = dq
            dq.append(ts_sec)

    def _current_qpc_sec(self) -> float:
        return time.perf_counter()

    def _compute_fps_and_low(self, timestamps: Deque[float], now_sec: float) -> Tuple[float, float]:
        # Evict entries older than 5 seconds
        cutoff_low = now_sec - self.LOW_WINDOW_SEC
        while timestamps and timestamps[0] < cutoff_low:
            timestamps.popleft()

        if len(timestamps) < 2:
            return 0.0, 0.0

        # If no frame presented in the last 1.25s, process is idle
        if (now_sec - timestamps[-1]) > 1.25:
            return 0.0, 0.0

        # Real-time FPS over the last 1.0s
        cutoff_fps = now_sec - self.FPS_WINDOW_SEC
        recent_first: Optional[float] = None
        recent_count = 0
        for ts in timestamps:
            if ts >= cutoff_fps:
                if recent_first is None:
                    recent_first = ts
                recent_count += 1

        if recent_count >= 2 and recent_first is not None:
            span = timestamps[-1] - recent_first
            fps = ((recent_count - 1) / span) if span > 0.01 else float(recent_count)
        else:
            fps = float(recent_count)

        fps = max(0.0, min(fps, 999.0))

        # True 1% Low FPS from frame-to-frame deltas over the rolling 5-second window
        deltas = []
        prev = timestamps[0]
        for ts in list(timestamps)[1:]:
            dt = ts - prev
            prev = ts
            if 0.0005 <= dt <= 1.0:
                deltas.append(dt)

        if deltas:
            deltas.sort(reverse=True)
            worst_n = max(1, int(len(deltas) * 0.01))
            avg_worst_dt = sum(deltas[:worst_n]) / worst_n
            one_pct_low = (1.0 / avg_worst_dt) if avg_worst_dt > 0.0 else 0.0
            one_pct_low = max(0.0, min(one_pct_low, fps))
        else:
            one_pct_low = fps

        return fps, one_pct_low

    def sample(self) -> Tuple[float, float]:
        if not self._available or self._user32 is None:
            return 0.0, 0.0

        now_sec = self._current_qpc_sec()
        fg_pid = _get_foreground_pid(self._user32)

        with self._lock:
            # Prune stale PIDs
            for store in (self._dxgi_ts, self._krl_ts):
                stale = [
                    pid for pid, dq in store.items()
                    if not dq or (now_sec - dq[-1]) > self.STALE_PID_SEC
                ]
                for pid in stale:
                    del store[pid]

            # 1. Prefer the active foreground window's PID (DXGI/D3D9 first, then DxgKrnl)
            if fg_pid > 4 and fg_pid != self._self_pid:
                dq = self._dxgi_ts.get(fg_pid)
                if dq and (now_sec - dq[-1]) <= 1.25:
                    return self._compute_fps_and_low(dq, now_sec)
                dq = self._krl_ts.get(fg_pid)
                if dq and (now_sec - dq[-1]) <= 1.25:
                    return self._compute_fps_and_low(dq, now_sec)

            # 2. Fallback to most active non-DWM rendering app (e.g. UWP / borderless on 2nd monitor)
            best_dq: Optional[Deque[float]] = None
            best_score = 0
            for store in (self._dxgi_ts, self._krl_ts):
                for pid, dq in store.items():
                    if pid == self._dwm_pid or not dq or (now_sec - dq[-1]) > 1.25:
                        continue
                    score = len(dq)
                    if score > best_score:
                        best_score = score
                        best_dq = dq
                if best_dq is not None:
                    break

            if best_dq is not None:
                return self._compute_fps_and_low(best_dq, now_sec)

            # 3. Last resort: DWM itself if desktop is actively animating
            if self._dwm_pid > 0:
                dq = self._krl_ts.get(self._dwm_pid) or self._dxgi_ts.get(self._dwm_pid)
                if dq and (now_sec - dq[-1]) <= 1.25:
                    return self._compute_fps_and_low(dq, now_sec)

        return 0.0, 0.0

    def _stop_control_session(self) -> None:
        if self._advapi32 is None:
            return
        try:
            stop_buf, _ = self._build_properties_buffer()
            self._advapi32.ControlTraceW(
                self._session_handle.value,
                self.SESSION_NAME,
                ctypes.byref(stop_buf),
                EVENT_TRACE_CONTROL_STOP,
            )
        except OSError:
            pass

    def close(self) -> None:
        self._stop_requested = True
        if self._advapi32 is not None:
            if self._trace_handle.value != INVALID_PROCESSTRACE_HANDLE:
                try:
                    self._advapi32.CloseTrace(self._trace_handle.value)
                except OSError:
                    pass
                self._trace_handle = ctypes.c_uint64(INVALID_PROCESSTRACE_HANDLE)
            self._stop_control_session()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._available = False


# ---------------------------------------------------------------------------
# Fallback: Win32 DWM Composition Timing (when launched without Admin rights)
# ---------------------------------------------------------------------------

class UNSIGNED_RATIO(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("uiNumerator", ctypes.c_uint32),
        ("uiDenominator", ctypes.c_uint32),
    ]


class DWM_TIMING_INFO(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rateRefresh", UNSIGNED_RATIO),
        ("qpcRefreshPeriod", ctypes.c_uint64),
        ("rateCompose", UNSIGNED_RATIO),
        ("qpcVBlank", ctypes.c_uint64),
        ("cRefresh", ctypes.c_uint64),
        ("cDXRefresh", ctypes.c_uint32),
        ("qpcCompose", ctypes.c_uint64),
        ("cFrame", ctypes.c_uint64),
        ("cDXPresent", ctypes.c_uint32),
        ("cRefreshFrame", ctypes.c_uint64),
        ("cFrameSubmitted", ctypes.c_uint64),
        ("cDXPresentSubmitted", ctypes.c_uint32),
        ("cFrameConfirmed", ctypes.c_uint64),
        ("cDXPresentConfirmed", ctypes.c_uint32),
        ("cRefreshConfirmed", ctypes.c_uint64),
        ("cDXRefreshConfirmed", ctypes.c_uint32),
        ("cFramesLate", ctypes.c_uint64),
        ("cFramesOutstanding", ctypes.c_uint32),
        ("cFrameDisplayed", ctypes.c_uint64),
        ("qpcFrameDisplayed", ctypes.c_uint64),
        ("cRefreshFrameDisplayed", ctypes.c_uint64),
        ("cFrameComplete", ctypes.c_uint64),
        ("qpcFrameComplete", ctypes.c_uint64),
        ("cFramePending", ctypes.c_uint64),
        ("qpcFramePending", ctypes.c_uint64),
        ("cFramesDisplayed", ctypes.c_uint64),
        ("cFramesComplete", ctypes.c_uint64),
        ("cFramesPending", ctypes.c_uint64),
        ("cFramesAvailable", ctypes.c_uint64),
        ("cFramesDropped", ctypes.c_uint64),
        ("cFramesMissed", ctypes.c_uint64),
        ("cRefreshNextDisplayed", ctypes.c_uint64),
        ("cRefreshNextPresented", ctypes.c_uint64),
        ("cRefreshesDisplayed", ctypes.c_uint64),
        ("cRefreshesPresented", ctypes.c_uint64),
        ("cRefreshStarted", ctypes.c_uint64),
        ("cPixelsReceived", ctypes.c_uint64),
        ("cPixelsDrawn", ctypes.c_uint64),
        ("cBuffersEmpty", ctypes.c_uint64),
    ]


class _DwmFpsProbe:
    """Fallback DWM composition probe used only when ETW cannot start (non-Admin)."""

    WINDOW_SEC = 5.0
    RECENT_FPS_WINDOW_SEC = 0.65

    def __init__(self) -> None:
        self._available = False
        self._dwmapi = None
        self._qpc_freq = 0.0
        self._prev_cframe: Optional[int] = None
        self._prev_qpc: Optional[int] = None
        self._last_active_mono: float = time.perf_counter()
        self._intervals: Deque[Tuple[float, int, float]] = deque(maxlen=600)
        self._frame_times: Deque[Tuple[float, float]] = deque(maxlen=600)

        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            freq = ctypes.c_int64(0)
            if not kernel32.QueryPerformanceFrequency(ctypes.byref(freq)) or freq.value <= 0:
                return
            self._qpc_freq = float(freq.value)

            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            dwmapi.DwmGetCompositionTimingInfo.argtypes = [
                wintypes.HWND,
                ctypes.POINTER(DWM_TIMING_INFO),
            ]
            dwmapi.DwmGetCompositionTimingInfo.restype = ctypes.c_long
            self._dwmapi = dwmapi

            info = self._query_dwm()
            if info is not None:
                self._prev_cframe = int(info.cFrame)
                self._prev_qpc = int(info.qpcCompose)
                self._available = True
        except OSError:
            self._available = False

    def _query_dwm(self) -> Optional[DWM_TIMING_INFO]:
        if self._dwmapi is None:
            return None
        info = DWM_TIMING_INFO()
        info.cbSize = ctypes.sizeof(DWM_TIMING_INFO)
        if self._dwmapi.DwmGetCompositionTimingInfo(None, ctypes.byref(info)) != 0:
            return None
        return info

    def sample(self) -> Tuple[float, float]:
        if not self._available:
            return 0.0, 0.0

        now = time.perf_counter()
        info = self._query_dwm()
        if info is None:
            return 0.0, 0.0

        cframe = int(info.cFrame)
        qpc = int(info.qpcCompose)

        if self._prev_cframe is not None and self._prev_qpc is not None:
            delta_frames = cframe - self._prev_cframe
            delta_qpc = qpc - self._prev_qpc
            if delta_frames > 0 and delta_qpc > 0:
                dt = delta_qpc / self._qpc_freq
                if 0.0005 <= dt <= 2.0:
                    self._intervals.append((now, delta_frames, dt))
                    avg_ft = max(0.001, min(dt / delta_frames, 1.0))
                    self._frame_times.append((now, avg_ft))
                    self._last_active_mono = now
                self._prev_cframe = cframe
                self._prev_qpc = qpc
            elif delta_frames < 0 or delta_qpc < 0:
                self._prev_cframe = cframe
                self._prev_qpc = qpc

        cutoff = now - self.WINDOW_SEC
        while self._intervals and self._intervals[0][0] < cutoff:
            self._intervals.popleft()
        while self._frame_times and self._frame_times[0][0] < cutoff:
            self._frame_times.popleft()

        if not self._intervals or (now - self._last_active_mono) > 1.5:
            return 0.0, 0.0

        recent_cutoff = now - self.RECENT_FPS_WINDOW_SEC
        recent_frames = 0
        recent_dt = 0.0
        for ts, frames, dt in reversed(self._intervals):
            if ts < recent_cutoff and recent_dt >= 0.25:
                break
            recent_frames += frames
            recent_dt += dt

        current_fps = (recent_frames / recent_dt) if recent_dt > 0.0 else 0.0
        current_fps = max(0.0, min(current_fps, 999.0))

        if self._frame_times:
            sorted_ft = sorted((ft for _, ft in self._frame_times), reverse=True)
            worst_count = max(1, int(len(sorted_ft) * 0.01))
            worst_avg_ft = sum(sorted_ft[:worst_count]) / worst_count
            one_pct_low = (1.0 / worst_avg_ft) if worst_avg_ft > 0.0 else 0.0
            one_pct_low = max(0.0, min(one_pct_low, current_fps))
        else:
            one_pct_low = current_fps

        return current_fps, one_pct_low


# ---------------------------------------------------------------------------
# GPU Utilization Probes (NVML direct DLL, fallback to Windows 10 PDH)
# ---------------------------------------------------------------------------

class _NvmlUtilization(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint32),
        ("memory", ctypes.c_uint32),
    ]


class _NvmlGpuProbe:
    """Zero-subprocess NVIDIA GPU probe via nvml.dll."""

    def __init__(self) -> None:
        self._lib = None
        self._handle = ctypes.c_void_p()
        self._available = False

        candidates = [
            "nvml.dll",
            os.path.join(
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                "NVIDIA Corporation",
                "NVSMI",
                "nvml.dll",
            ),
        ]
        for dll_path in candidates:
            try:
                lib = ctypes.WinDLL(dll_path)
                init_fn = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit", None)
                get_handle_fn = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(
                    lib, "nvmlDeviceGetHandleByIndex", None
                )
                get_util_fn = getattr(lib, "nvmlDeviceGetUtilizationRates", None)
                if not (init_fn and get_handle_fn and get_util_fn):
                    continue

                if init_fn() != 0:
                    continue

                handle = ctypes.c_void_p()
                if get_handle_fn(ctypes.c_uint32(0), ctypes.byref(handle)) != 0:
                    shutdown_fn = getattr(lib, "nvmlShutdown", None)
                    if shutdown_fn:
                        shutdown_fn()
                    continue

                self._lib = lib
                self._handle = handle
                self._get_util = get_util_fn
                self._available = True
                break
            except OSError:
                continue

    @property
    def available(self) -> bool:
        return self._available

    def read_percent(self) -> Optional[float]:
        if not self._available or self._lib is None:
            return None
        util = _NvmlUtilization()
        if self._get_util(self._handle, ctypes.byref(util)) == 0:
            return float(max(0, min(util.gpu, 100)))
        return None

    def close(self) -> None:
        if self._available and self._lib is not None:
            shutdown_fn = getattr(self._lib, "nvmlShutdown", None)
            if shutdown_fn:
                try:
                    shutdown_fn()
                except OSError:
                    pass
            self._available = False


class _PdhValueUnion(ctypes.Union):
    _fields_ = [
        ("longValue", ctypes.c_int32),
        ("doubleValue", ctypes.c_double),
        ("largeValue", ctypes.c_int64),
        ("AnsiStringValue", ctypes.c_char_p),
        ("WideStringValue", ctypes.c_wchar_p),
    ]


class _PdhFmtCounterValue(ctypes.Structure):
    _fields_ = [
        ("CStatus", ctypes.c_uint32),
        ("value", _PdhValueUnion),
    ]


class _PdhFmtCounterValueItemW(ctypes.Structure):
    _fields_ = [
        ("szName", ctypes.c_wchar_p),
        ("FmtValue", _PdhFmtCounterValue),
    ]


class _PdhGpuProbe:
    """Universal Windows 10 WDDM 2.0+ GPU probe (AMD / Intel / NVIDIA) via pdh.dll."""

    PDH_FMT_DOUBLE = 0x00000200
    PDH_MORE_DATA = 0x800007D2
    PDH_CSTATUS_VALID_DATA = 0x00000000
    PDH_CSTATUS_NEW_DATA = 0x00000001

    def __init__(self) -> None:
        self._pdh = None
        self._query = ctypes.c_void_p()
        self._counter = ctypes.c_void_p()
        self._available = False

        try:
            pdh = ctypes.WinDLL("pdh.dll")
            pdh.PdhOpenQueryW.argtypes = [
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            pdh.PdhOpenQueryW.restype = ctypes.c_uint32

            pdh.PdhAddEnglishCounterW.argtypes = [
                ctypes.c_void_p,
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32

            pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
            pdh.PdhCollectQueryData.restype = ctypes.c_uint32

            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_void_p,
            ]
            pdh.PdhGetFormattedCounterArrayW.restype = ctypes.c_uint32

            pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
            pdh.PdhCloseQuery.restype = ctypes.c_uint32

            if pdh.PdhOpenQueryW(None, None, ctypes.byref(self._query)) != 0:
                return

            counter_path = r"\GPU Engine(*engtype_3D)\Utilization Percentage"
            if pdh.PdhAddEnglishCounterW(self._query, counter_path, None, ctypes.byref(self._counter)) != 0:
                pdh.PdhCloseQuery(self._query)
                return

            pdh.PdhCollectQueryData(self._query)
            self._pdh = pdh
            self._available = True
        except (OSError, AttributeError):
            self._available = False

    @property
    def available(self) -> bool:
        return self._available

    def read_percent(self) -> Optional[float]:
        if not self._available or self._pdh is None:
            return None

        if self._pdh.PdhCollectQueryData(self._query) != 0:
            return None

        buf_size = ctypes.c_uint32(0)
        item_count = ctypes.c_uint32(0)
        status = self._pdh.PdhGetFormattedCounterArrayW(
            self._counter,
            self.PDH_FMT_DOUBLE,
            ctypes.byref(buf_size),
            ctypes.byref(item_count),
            None,
        )
        if status != self.PDH_MORE_DATA or buf_size.value == 0:
            return 0.0

        raw_buf = (ctypes.c_byte * buf_size.value)()
        status = self._pdh.PdhGetFormattedCounterArrayW(
            self._counter,
            self.PDH_FMT_DOUBLE,
            ctypes.byref(buf_size),
            ctypes.byref(item_count),
            ctypes.byref(raw_buf),
        )
        if status != 0:
            return None

        items = ctypes.cast(raw_buf, ctypes.POINTER(_PdhFmtCounterValueItemW))
        total = 0.0
        for idx in range(item_count.value):
            c_status = items[idx].FmtValue.CStatus
            if c_status in (self.PDH_CSTATUS_VALID_DATA, self.PDH_CSTATUS_NEW_DATA):
                val = items[idx].FmtValue.value.doubleValue
                if val > 0.0:
                    total += val

        return float(max(0.0, min(total, 100.0)))

    def close(self) -> None:
        if self._available and self._pdh is not None:
            try:
                self._pdh.PdhCloseQuery(self._query)
            except OSError:
                pass
            self._available = False


# ---------------------------------------------------------------------------
# Threaded Metrics Coordinator
# ---------------------------------------------------------------------------

class MetricsTracker:
    """Background telemetry sampler keeping UI thread non-blocking and lightweight."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._extra_enabled = True
        self._snapshot = MetricsSnapshot()

        self._etw_probe = _EtwFpsProbe()
        self._dwm_probe = None if self._etw_probe.available else _DwmFpsProbe()

        self._gpu_probe: Optional[object] = None
        nvml = _NvmlGpuProbe()
        if nvml.available:
            self._gpu_probe = nvml
        else:
            pdh = _PdhGpuProbe()
            if pdh.available:
                self._gpu_probe = pdh

        psutil.cpu_percent(interval=None)

        self._thread = threading.Thread(
            target=self._run_loop,
            name="NeonFPS-Metrics",
            daemon=True,
        )

    @property
    def etw_active(self) -> bool:
        return self._etw_probe.available

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def set_extra_metrics_enabled(self, enabled: bool) -> None:
        self._extra_enabled = enabled

    def get_snapshot(self) -> MetricsSnapshot:
        with self._lock:
            return self._snapshot

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._etw_probe.close()
        if self._gpu_probe is not None and hasattr(self._gpu_probe, "close"):
            self._gpu_probe.close()

    def _run_loop(self) -> None:
        tick = 0
        cpu_pct = 0.0
        ram_pct = psutil.virtual_memory().percent
        gpu_pct: Optional[float] = None
        etw_ok = self._etw_probe.available

        while not self._stop_event.is_set():
            if etw_ok:
                fps, one_pct_low = self._etw_probe.sample()
            elif self._dwm_probe is not None:
                fps, one_pct_low = self._dwm_probe.sample()
            else:
                fps, one_pct_low = 0.0, 0.0

            # Poll CPU / RAM / GPU once per second (every 5 ticks at 200ms)
            if tick % 5 == 0 and self._extra_enabled:
                cpu_pct = psutil.cpu_percent(interval=None)
                ram_pct = psutil.virtual_memory().percent
                if self._gpu_probe is not None:
                    gpu_pct = self._gpu_probe.read_percent()

            with self._lock:
                self._snapshot = MetricsSnapshot(
                    fps=fps,
                    one_percent_low=one_pct_low,
                    cpu_percent=cpu_pct,
                    ram_percent=ram_pct,
                    gpu_percent=gpu_pct,
                    etw_active=etw_ok,
                )

            tick += 1
            self._stop_event.wait(0.2)
