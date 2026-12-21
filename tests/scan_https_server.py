"""Disposable server in a separate process. Synthetic fixtures only."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import multiprocessing
from pathlib import Path
import socket
import ssl
from tempfile import TemporaryDirectory
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from werkzeug.serving import make_server, WSGIRequestHandler

from pilot_https import LocalHTTPS


def certificate():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode(), key


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


def serve(channel, stop, url, objects, data, clamav, fault, port):
    from test_scan_postgres import portal
    pem, key = certificate()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with TemporaryDirectory() as tmp:
        bundle = Path(tmp) / 'loopback.pem'
        bundle.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()) + pem.encode())
        context.load_cert_chain(bundle)
    with portal(url, objects, data, clamav=clamav) as app:
        def dispatch(env, start):
            nonlocal fault
            if env['PATH_INFO'] not in LocalHTTPS.routes or env['QUERY_STRING']:
                start('404 Not Found', [])
                return []
            if fault == 'delay':
                time.sleep(1)
            response = app(env, start)
            if fault == 'drop' and env['PATH_INFO'].endswith('/result'):
                fault = None
                env['werkzeug.socket'].shutdown(socket.SHUT_RDWR)
            return response

        with make_server('127.0.0.1', port, dispatch, ssl_context=context,
                         request_handler=Quiet, threaded=True) as server:
            server.timeout = 0.2
            channel.send((server.server_port, pem))
            while not stop.is_set():
                server.handle_request()


@contextmanager
def network(url, objects, data, *, clamav=False, fault=None, port=0):
    ctx = multiprocessing.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    stop = ctx.Event()
    child = ctx.Process(target=serve, args=(writer, stop, url, objects, data, clamav, fault, port))
    child.start()
    writer.close()
    try:
        if not reader.poll(60):
            raise TimeoutError('Local TLS server startup')
        bound, pem = reader.recv()
        yield LocalHTTPS(bound, pem, host='localhost'), pem
    finally:
        reader.close()
        stop.set()
        child.join(10)
        if child.is_alive():
            child.terminate()
            child.join(5)
        assert child.exitcode == 0
