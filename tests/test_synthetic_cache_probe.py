"""No network. Test the difference between response metadata and the received body."""
from hashlib import sha256
from io import BytesIO

import pytest

from verification import synthetic_cache_probe as probe


class Response:
    status = 200

    def __init__(self, data):
        self.read = BytesIO(data).read

    def getheader(self, key, default=None):
        return {'CF-Cache-Status': 'HIT', 'Content-Type': 'application/pdf',
                'Content-Length': '5012'}.get(key, default)


@pytest.mark.parametrize('body,expected', [
    (b'', 'empty'), (b'%PDF-short', 'other_or_partial_pdf'),
    (b'x' * 6000, 'over_limit'), (b'x' * 5012, 'fixture_match'),
])
def test_bounded_comparison(monkeypatch, body, expected):
    monkeypatch.setattr(probe, 'EXPECTED', sha256(b'x' * 5012).hexdigest())
    result = probe.classify(Response(body))
    assert result['body'] == expected
    assert result['advertised_size_match'] and result['advertised_pdf']
    assert result['bytes_observed'] == min(5013, len(body))


def test_header_only_failure():
    def fail(limit):
        raise TimeoutError('private')

    response = Response(b'')
    response.read = fail
    result = probe.classify(response)
    assert result['body'] == 'unverified' and result['bytes_observed'] is None
    assert 'private' not in str(result)
