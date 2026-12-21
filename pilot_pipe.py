"""One local, single-instance Windows pipe. No TCP, pickle or shared spool."""
from contextlib import contextmanager
import json
import re


def validate_ready(packet, session, sid):
    """Validate the first message from the restricted runtime."""
    try:
        value = json.loads(packet.decode('ascii'))
    except (UnicodeDecodeError, ValueError, AttributeError):
        raise PermissionError('invalid_handshake') from None
    if value != {'kind': 'ready', 'session': session, 'sid': sid}:
        raise PermissionError('identity_or_session_mismatch')


def peer_sid(handle):
    """Return the SID of the process connected to this server pipe handle."""
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL('kernel32', use_last_error=True)
    adv = c.WinDLL('advapi32', use_last_error=True)
    kernel.GetNamedPipeClientProcessId.argtypes = (w.HANDLE, c.POINTER(w.ULONG))
    kernel.GetNamedPipeClientProcessId.restype = w.BOOL
    kernel.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    kernel.LocalFree.argtypes = (c.c_void_p,)
    adv.OpenProcessToken.argtypes = (w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    adv.OpenProcessToken.restype = w.BOOL
    adv.GetTokenInformation.argtypes = (w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD))
    adv.GetTokenInformation.restype = w.BOOL
    adv.ConvertSidToStringSidW.argtypes = (c.c_void_p, c.POINTER(w.LPWSTR))
    adv.ConvertSidToStringSidW.restype = w.BOOL
    pid = w.ULONG()
    if not kernel.GetNamedPipeClientProcessId(handle, c.byref(pid)):
        raise OSError(c.get_last_error(), 'pipe_peer_query_failed')
    process = kernel.OpenProcess(0x1000, False, pid.value)
    if not process:
        raise OSError(c.get_last_error(), 'pipe_peer_open_failed')
    token = w.HANDLE()
    try:
        if not adv.OpenProcessToken(process, 0x0008, c.byref(token)):
            raise OSError(c.get_last_error(), 'pipe_peer_token_failed')
        needed = w.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, c.byref(needed))
        if not needed.value:
            raise OSError(c.get_last_error(), 'pipe_peer_sid_failed')
        buf = c.create_string_buffer(needed.value)
        if not adv.GetTokenInformation(token, 1, buf, needed, c.byref(needed)):
            raise OSError(c.get_last_error(), 'pipe_peer_sid_failed')
        sid_ptr = c.cast(buf, c.POINTER(c.c_void_p))[0]
        text = w.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid_ptr, c.byref(text)):
            raise OSError(c.get_last_error(), 'pipe_peer_sid_failed')
        try:
            return text.value
        finally:
            kernel.LocalFree(text)
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)


@contextmanager
def scanner_connection(session, sid, timeout=360):
    import ctypes as c
    from ctypes import wintypes as w
    import _winapi
    from multiprocessing.connection import PipeConnection

    if not re.fullmatch(r'[0-9a-f]{32}', session) or not re.fullmatch(r'S-1-5-21-(?:\d+-){3}\d+', sid):
        raise ValueError('Expected an isolated session and local scanner SID')
    name = r'\\.\pipe\RamosoloPilot-' + session
    kernel = c.WinDLL('kernel32', use_last_error=True)
    adv = c.WinDLL('advapi32', use_last_error=True)

    class Security(c.Structure):
        _fields_ = [('length', w.DWORD), ('descriptor', c.c_void_p), ('inherit', w.BOOL)]

    convert = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.c_void_p)
    create = kernel.CreateNamedPipeW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, c.POINTER(Security))
    create.restype = w.HANDLE
    sd = c.c_void_p()
    if not convert(f'D:P(A;;GRGW;;;{sid})', 1, c.byref(sd), None):
        raise c.WinError(c.get_last_error())
    try:
        # Duplex + first instance + overlapped. Message mode, reject remote clients.
        handle = create(name, 0x40080003, 0x0E, 1, 2097216, 4096, 0,
                        c.byref(Security(c.sizeof(Security), sd.value, False)))
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
    finally:
        kernel.LocalFree(sd)
    with PipeConnection(handle) as conn:
        pending = _winapi.ConnectNamedPipe(handle, overlapped=True)
        if _winapi.WaitForSingleObject(pending.event, timeout * 1000) != 0:
            pending.cancel()
            pending.GetOverlappedResult(True)
            raise TimeoutError('Scanner did not join')
        _, error = pending.GetOverlappedResult(True)
        if error not in (0, 535):
            raise OSError(error, 'Scanner connection failed')
        if peer_sid(handle) != sid:
            raise PermissionError('pipe_peer_identity_mismatch')
        if not conn.poll(timeout * 1000):
            raise TimeoutError('pipe_handshake_timeout')
        validate_ready(conn.recv_bytes(4096), session, sid)
        conn.send_bytes(json.dumps({'kind': 'accepted', 'session': session}).encode('ascii'))
        yield conn
