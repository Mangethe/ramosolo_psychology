"""Offline evaluator for the approved synthetic fixture. No network or credential handling."""
from hashlib import sha256
from http.client import HTTPException

SIZE = 5012
EXPECTED = '528e20e30856d0cf09f45359851a0ad552dc8a6f88b92d477366135c2e87711e'


def classify(response):
    """Call on a fresh GET response before any status exception. Caller closes the stream."""
    status = response.status
    cache = response.getheader('CF-Cache-Status', '').upper()
    evidence = {
        'status': status if type(status) is int and 100 <= status <= 599 else None,
        'cache': cache if cache in ('HIT', 'MISS', 'DYNAMIC', 'BYPASS') else 'other',
        'advertised_pdf': response.getheader('Content-Type', '').split(';')[0].strip() == 'application/pdf',
        'advertised_size_match': response.getheader('Content-Length') == str(SIZE),
        'bytes_observed': None,
        'body': 'unverified',
    }
    try:
        data = response.read(SIZE + 1)
    except (OSError, HTTPException):
        return evidence
    evidence['bytes_observed'] = len(data)
    if len(data) == SIZE and sha256(data).hexdigest() == EXPECTED:
        evidence['body'] = 'fixture_match'
    elif data.startswith(b'%PDF-'):
        evidence['body'] = 'other_or_partial_pdf'
    elif len(data) > SIZE:
        evidence['body'] = 'over_limit'
    else:
        evidence['body'] = 'nonmatching' if data else 'empty'
    return evidence
