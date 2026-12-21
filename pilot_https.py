"""Separate loopback and pinned staging transports. No ambient proxy or cookies."""
import http.client
import json as codec
import ssl


class Reply:
    def __init__(self, status, data):
        self.status_code = status
        self.data = data

    def get_json(self):
        try:
            return codec.loads(self.data)
        except (ValueError, UnicodeError):
            raise OSError('Invalid worker response') from None


STAGING_HOST = 'ramosolo-staging-9snx.onrender.com'


class LocalHTTPS:
    routes = frozenset('/_pilot/scan/' + op for op in ('claim', 'fetch', 'heartbeat', 'result'))

    def __init__(self, port, ca, *, host='127.0.0.1', timeout=10):
        if host not in ('127.0.0.1', 'localhost') or not 0 < timeout <= 30:
            raise ValueError('Local rehearsal only')
        self.host, self.port, self.timeout = host, port, timeout
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_verify_locations(cadata=ca)

    def post(self, path, *, json, headers):
        if path not in self.routes:
            raise ValueError('Unknown worker operation')
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context,
                                                 timeout=self.timeout)
        try:
            payload = codec.dumps(json).encode('ascii')
            if len(payload) > 2048:
                raise ValueError('Worker request too large')
            connection.request('POST', path, payload, {
                'Authorization': headers['Authorization'], 'Content-Type': 'application/json'})
            response = connection.getresponse()
            if response.status != 200:
                return Reply(response.status, b'')
            fetch = path.endswith('/fetch')
            limit = 2097152 if fetch else 2048
            expected = 'application/octet-stream' if fetch else 'application/json'
            if (response.headers.get_content_type() != expected or response.length is None
                    or not 0 < response.length <= limit):
                raise OSError('Invalid worker response')
            return Reply(200, response.read())
        except http.client.HTTPException:
            raise OSError('Worker connection interrupted') from None
        finally:
            connection.close()


class StagingHTTPS(LocalHTTPS):
    """Explicit operator choice only. Never infer the destination from a job."""

    def __init__(self, hostname, *, timeout=10):
        if hostname != STAGING_HOST or not 0 < timeout <= 30:
            raise ValueError('Invalid staging destination')
        self.host, self.port, self.timeout = hostname, 443, timeout
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_default_certs()
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2

    def post(self, path, *, json, headers):
        if (self.host != STAGING_HOST or self.port != 443 or not self.context.check_hostname
                or self.context.verify_mode != ssl.CERT_REQUIRED):
            raise ValueError('Invalid staging transport')
        return super().post(path, json=json, headers=headers)
