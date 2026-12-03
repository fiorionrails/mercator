"""Windows instance control and FFmpeg process lifetime."""

import ctypes
from ctypes import wintypes


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
handle = wintypes.HANDLE
dword = wintypes.DWORD
boolean = wintypes.BOOL


def bind(name, result, *arguments):
    function = getattr(kernel, name)
    function.restype = result
    function.argtypes = arguments
    return function


create_mutex = bind("CreateMutexW", handle, ctypes.c_void_p, boolean, wintypes.LPCWSTR)
create_event = bind("CreateEventW", handle, ctypes.c_void_p, boolean, boolean, wintypes.LPCWSTR)
open_event = bind("OpenEventW", handle, dword, boolean, wintypes.LPCWSTR)
set_event = bind("SetEvent", boolean, handle)
close_handle = bind("CloseHandle", boolean, handle)
wait_for_object = bind("WaitForSingleObject", dword, handle, dword)
create_job = bind("CreateJobObjectW", handle, ctypes.c_void_p, wintypes.LPCWSTR)
set_job_info = bind("SetInformationJobObject", boolean, handle, ctypes.c_int, ctypes.c_void_p, dword)
open_process = bind("OpenProcess", handle, dword, boolean, dword)
assign_process = bind("AssignProcessToJobObject", boolean, handle, handle)

MUTEX_NAME = r"Global\PadariaAnalyticsRecorder"
EVENT_NAME = r"Global\PadariaAnalyticsRecorderStop"


class InstanceRunning(Exception):
    pass


class Instance:
    def __enter__(self):
        self.mutex = create_mutex(None, False, MUTEX_NAME)
        if not self.mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            close_handle(self.mutex)
            raise InstanceRunning
        self.event = create_event(None, True, False, EVENT_NAME)
        if not self.event:
            error = ctypes.WinError(ctypes.get_last_error())
            close_handle(self.mutex)
            raise error
        return self

    def __exit__(self, *_):
        close_handle(self.event)
        close_handle(self.mutex)

    def wait(self, seconds):
        # Keep each wait short in the caller so Ctrl+C can be delivered promptly.
        result = wait_for_object(self.event, int(seconds * 1000))
        if result == 0xFFFFFFFF:  # WAIT_FAILED
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0


def request_stop():
    event = open_event(0x0002, False, EVENT_NAME)  # EVENT_MODIFY_STATE
    if not event:
        error = ctypes.get_last_error()
        if error == 2:  # ERROR_FILE_NOT_FOUND
            return False
        raise ctypes.WinError(error)
    try:
        if not set_event(event):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close_handle(event)
    return True


class BasicJobLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
        ("flags", dword), ("minimum_working_set", ctypes.c_size_t),
        ("maximum_working_set", ctypes.c_size_t), ("active_processes", dword),
        ("affinity", ctypes.c_size_t), ("priority_class", dword),
        ("scheduling_class", dword),
    ]


class ExtendedJobLimits(ctypes.Structure):
    _fields_ = [
        ("basic", BasicJobLimits), ("io_counters", ctypes.c_ulonglong * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class ProcessJob:
    def __enter__(self):
        self.job = create_job(None, None)
        if not self.job:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedJobLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not set_job_info(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            close_handle(self.job)
            raise error
        return self

    def __exit__(self, *_):
        close_handle(self.job)

    def attach(self, pid):
        process = open_process(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not assign_process(self.job, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            close_handle(process)
