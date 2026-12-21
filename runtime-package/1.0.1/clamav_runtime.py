"""Restricted Windows entry point. Only deploy this and clamav_adapter.py."""
import _winapi
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime
from hashlib import sha256
import json
import msvcrt
from multiprocessing.connection import Client
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import tempfile
import time

root = Path(r'C:\ProgramData\RamosoloScanPilot')
db = root / 'db'
wd = root / 'scan-tmp'
bin_dir = None


def require(ok):
    if not ok:
        raise RuntimeError('Local scanner safety check failed')


def connect_with_retry(connect, deadline_seconds=240, clock=time.monotonic,
                       sleep=time.sleep, interval=1):
    """Retry only pipe-not-created yet; authentication/ACL errors are fatal."""
    deadline = clock() + deadline_seconds
    while True:
        try:
            return connect()
        except FileNotFoundError:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError('pipe_startup_timeout') from None
            sleep(min(interval, remaining))


def identity(name, scratch):
    buf = c.create_unicode_buffer(257)
    require(c.windll.advapi32.GetUserNameW(buf, c.byref(c.c_ulong(257))))
    require(buf.value == name and not c.windll.shell32.IsUserAnAdmin())
    require(Path.cwd().resolve() == scratch and Path(tempfile.gettempdir()).resolve() == scratch)
    require(all(p.resolve() == p for p in (root, root / 'engine', db, scratch)))
    require(Path(__file__).resolve().parent == root / 'engine' / 'local-adapter')
    require(sys.flags.isolated == 1)
    from clamav_adapter import classify as _classify
    import clamav_adapter
    require(Path(clamav_adapter.__file__).resolve().parent == Path(__file__).resolve().parent)
    exe, = (root / 'engine').rglob('clamscan.exe')
    require(exe.resolve() == exe)
    return exe.parent


# Windows Job Object layout from JOBOBJECT_EXTENDED_LIMIT_INFORMATION (64-bit).
k=c.WinDLL('kernel32',use_last_error=True)
H=w.HANDLE
D=w.DWORD
Z=c.c_size_t
class Limits(c.Structure):
    _fields_=[('pt',c.c_int64),('jt',c.c_int64),('flags',D),('min',Z),('max',Z),('active',D),('aff',Z),('priority',D),('sched',D)]
class Extended(c.Structure):
    _fields_=[('basic',Limits),('io',c.c_uint64*6),('process',Z),('memory',Z),('peak',Z),('total',Z)]
def fn(name,restype,*args):
    api=getattr(k,name)
    api.argtypes=args
    api.restype=restype
    return api
create=fn('CreateJobObjectW',H,H,w.LPCWSTR)
setjob=fn('SetInformationJobObject',w.BOOL,H,c.c_int,c.c_void_p,D)
assign=fn('AssignProcessToJobObject',w.BOOL,H,H)
resume=fn('ResumeThread',D,H)
kill=fn('TerminateJobObject',w.BOOL,H,D)
def run(argv,data,limit,interrupt=False):
    with tempfile.TemporaryDirectory(dir=wd, prefix='clam-job-') as tmp:
        env=dict(os.environ,TEMP=tmp,TMP=tmp,TMPDIR=tmp)
        args=[v.replace('JOBDIR',tmp) for v in argv]
        with tempfile.TemporaryFile(dir=tmp) as src,tempfile.TemporaryFile(dir=tmp) as dst:
            src.write(data)
            src.seek(0)
            si=sp.STARTUPINFO()
            si.dwFlags=sp.STARTF_USESTDHANDLES
            si.hStdInput=msvcrt.get_osfhandle(src.fileno())
            si.hStdOutput=si.hStdError=msvcrt.get_osfhandle(dst.fileno())
            handles=[si.hStdInput,si.hStdOutput]
            si.lpAttributeList={'handle_list':handles}
            job=create(None,None)
            require(job)
            hp=ht=None
            try:
                limits=Extended()
                limits.basic.flags=0x2000|0x200|0x8
                limits.basic.active=1
                limits.memory=4*1024**3
                require(setjob(job,9,c.byref(limits),c.sizeof(limits)))
                for h in handles: os.set_handle_inheritable(h,True)
                hp,ht,_,_=_winapi.CreateProcess(args[0],sp.list2cmdline(args),None,None,True,sp.CREATE_NO_WINDOW|4,env,tmp,si)
                for h in handles: os.set_handle_inheritable(h,False)
                require(assign(job,hp))
                require(resume(ht)==1)
                waited=_winapi.WaitForSingleObject(hp,limit)
                if waited==258:
                    if interrupt:
                        _winapi.CloseHandle(job)
                        job=None
                    else:
                        require(kill(job,77))
                    require(_winapi.WaitForSingleObject(hp,5000)==0)
                    return (-2 if interrupt else -1), b''
                require(waited==0)
                code=_winapi.GetExitCodeProcess(hp)
                dst.seek(0)
                output=dst.read(65537)
                require(len(output)<=65536)
                return code,output
            finally:
                if job: _winapi.CloseHandle(job)
                if hp:
                    if _winapi.WaitForSingleObject(hp,0)==258:
                        _winapi.TerminateProcess(hp,78)
                        _winapi.WaitForSingleObject(hp,5000)
                    _winapi.CloseHandle(hp)
                if ht: _winapi.CloseHandle(ht)


def properties():
    versions = {}
    for name in ('main', 'daily', 'bytecode'):
        file, = [p for p in db.iterdir() if p.stem == name and p.suffix in ('.cvd', '.cld')]
        require(file.resolve() == file)
        result = sp.run([bin_dir / 'sigtool.exe', '--info', file], capture_output=True,
                        timeout=25, check=True, creationflags=sp.CREATE_NO_WINDOW)
        text = result.stdout.decode('ascii', 'strict')
        versions[name] = re.search(r'(?m)^Version:\s*(\d+)\s*$', text)[1]
        if name == 'daily':
            raw = re.search(r'Build time:\s*([0-9A-Za-z +:-]+)', text)[1]
            stamp = int(datetime.strptime(raw.strip(), '%d %b %Y %H:%M %z').timestamp())
    version = sp.run([bin_dir / 'clamscan.exe', '--database=' + str(db), '--version'],
                     capture_output=True, timeout=15, check=True, creationflags=sp.CREATE_NO_WINDOW)
    match = re.match(rb'ClamAV (\d+\.\d+\.\d+)/(\d+)/', version.stdout)
    require(match and match[2].decode() == versions['daily'] and 0 <= time.time() - stamp <= 86400)
    engine = 'ClamAV ' + match[1].decode() + ' daily/{daily} main/{main} bytecode/{bytecode}'.format(**versions)
    return {'engine': engine, 'stamp': stamp}


def inventory():
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ino) for p in db.iterdir())


def scan(data, mode, expected, before):
    from clamav_adapter import classify
    require(Path(__import__('clamav_adapter').__file__).resolve().parent == Path(__file__).resolve().parent)
    require(mode in ('scan', 'limit', 'timeout', 'interrupt'))
    require(0 < len(data) <= 2097152)
    require(before == inventory() and 0 <= time.time() - expected['stamp'] <= 86400)
    require(not any(wd.glob('clam-job-*')))
    args = [str(bin_dir / 'clamscan.exe'), '--database=' + str(db), '--tempdir=JOBDIR',
            '--official-db-only=yes', '--max-filesize=' + ('100' if mode == 'limit' else '8M'),
            '--max-scansize=32M', '--max-files=100', '--max-recursion=8',
            '--max-scantime=60000', '--alert-exceeds-max=yes', '-']
    code, output = run(args, data, 500 if mode in ('timeout', 'interrupt') else 120000,
                       interrupt=mode == 'interrupt')
    require(not any(wd.glob('clam-job-*')) and before == inventory())
    require(0 <= time.time() - expected['stamp'] <= 86400)
    verdict = classify(code, output, expected['engine'].split()[1])
    warnings = any(marker in output.lower() for marker in
                   (b'warning', b'error', b'limit', b'exceeded', b'skipped'))
    if mode != 'scan':
        verdict = 'error'
    return dict(expected, digest=sha256(data).hexdigest(), verdict=verdict, cleanup=True,
                code=code, warning=warnings, limit=b'Exceeded' in output or b'Limit' in output)


def serve(session):
    require(re.fullmatch('[a-f0-9]{32}', session))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sid = current_sid()
    client = connect_with_retry(lambda: Client(r'\\.\pipe\RamosoloPilot-' + session, family='AF_PIPE'))
    with client:
        deadline = time.monotonic() + 240
        client.send_bytes(json.dumps({'kind': 'ready', 'session': session, 'sid': sid}).encode('ascii'))
        if not client.poll(max(0, deadline - time.monotonic())):
            raise TimeoutError('pipe_handshake_timeout')
        try:
            accepted = json.loads(client.recv_bytes(4096).decode('ascii'))
        except (ValueError, UnicodeDecodeError, EOFError):
            raise PermissionError('pipe_handshake_rejected') from None
        if accepted != {'kind': 'accepted', 'session': session}:
            raise PermissionError('pipe_handshake_rejected')
        expected = None
        for _ in range(16):
            if not client.poll(240):
                return
            try:
                packet = client.recv_bytes(2097216)
            except EOFError:
                return
            try:
                op, data = packet.split(b'\n', 1)
                if op == b'info' and not data:
                    before = inventory()
                    expected = properties()
                    require(before == inventory())
                    reply = expected
                else:
                    require(expected is not None)
                    reply = scan(data, op.decode('ascii'), expected, before)
                    expected = None
            except Exception as exc:
                expected = None
                reply = {'verdict': 'error', 'reason': type(exc).__name__}
            client.send_bytes(json.dumps(reply).encode('ascii'))


def current_sid():
    adv = c.WinDLL('advapi32', use_last_error=True)
    kernel = c.WinDLL('kernel32', use_last_error=True)
    adv.OpenProcessToken.argtypes = (w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    adv.OpenProcessToken.restype = w.BOOL
    adv.GetTokenInformation.argtypes = (w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD))
    adv.GetTokenInformation.restype = w.BOOL
    adv.ConvertSidToStringSidW.argtypes = (c.c_void_p, c.POINTER(w.LPWSTR))
    adv.ConvertSidToStringSidW.restype = w.BOOL
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.LocalFree.argtypes = (c.c_void_p,)
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    token = w.HANDLE()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, c.byref(token)):
        raise c.WinError(c.get_last_error())
    try:
        needed = w.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, c.byref(needed))
        if not needed.value:
            raise c.WinError(c.get_last_error())
        buf = c.create_string_buffer(needed.value)
        if not adv.GetTokenInformation(token, 1, buf, needed, c.byref(needed)):
            raise c.WinError(c.get_last_error())
        sid_ptr = c.cast(buf, c.POINTER(c.c_void_p))[0]
        text = w.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid_ptr, c.byref(text)):
            raise c.WinError(c.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


if __name__ == '__main__':
    if sys.argv[1:] == ['update']:
        bin_dir = identity('RamosoloUpdate', root / 'update-tmp')
        sp.run([bin_dir / 'freshclam.exe', '--config-file=' + str(root / 'config' / 'freshclam.conf'),
                '--datadir=' + str(db)], timeout=420, check=True, capture_output=True,
               creationflags=sp.CREATE_NO_WINDOW)
    else:
        bin_dir = identity('RamosoloScan', wd)
        serve(sys.argv[1])

