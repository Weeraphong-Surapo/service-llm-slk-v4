"""Entrepreneur lookup by tax ID (registered juristic persons), used when the customer registry has no answer.

GET {ENTREPRENEUR_API_URL}/{tax_id} with the X-API-Key header. Without ENTREPRENEUR_API_KEY the lookup is off.
Only IDs with a valid check digit are sent. A found record is cached for ENTREPRENEUR_CACHE_DAYS (default 30), a
404 for one day. Network errors and other statuses are not cached and give None, so OCR never fails because of it.
"""
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing

LOG = logging.getLogger(__name__)
_lock = threading.Lock()
DEFAULT_URL = 'https://seminar2515.com/api/entrepreneurs'
HAS_FORM = re.compile(r'^(บริษัท|บจก|บมจ|ห้างหุ้นส่วน|หจก|ห้างหุ้นส่วนสามัญ)')


def _path():
    from .v2_registry import _path as registry_path
    return registry_path()


def _db(path):
    c = sqlite3.connect(path, timeout=10)
    c.execute('CREATE TABLE IF NOT EXISTS entrepreneurs(tax_id TEXT PRIMARY KEY, name TEXT, address TEXT, fetched REAL)')
    return c


def full_name(data):
    """Legal name with its form word: the API gives 'พงษ์จิตต์ จำกัด' and type 'บริษัทจำกัด'."""
    name = re.sub(r'\s+', ' ', str(data.get('legal_name') or data.get('name') or '')).strip()
    kind = str(data.get('juristic_type') or '').strip()
    if not name or HAS_FORM.match(name):
        return name or None
    if kind.startswith('บริษัท'):
        return f'บริษัท {name}'
    if kind.startswith('ห้างหุ้นส่วน'):
        return f'{kind} {name}'
    return name


def clean_address(a):
    a = re.sub(r'\s+', ' ', str(a or '')).strip().replace('เขตเขต', 'เขต')  # the source repeats 'เขต' for some districts
    return a or None


def _cached(c, tax_id):
    row = c.execute('SELECT name, address, fetched FROM entrepreneurs WHERE tax_id=?', (tax_id,)).fetchone()
    if not row:
        return None
    name, addr, at = row
    ttl = float(os.getenv('ENTREPRENEUR_CACHE_DAYS', '30')) if name else 1.0
    return (name, addr) if time.time() - at < ttl * 86400 else None


def _fetch(tax_id):
    """(name, address) from the API; (None, None) when it has no such ID; raises on any other failure."""
    key = os.getenv('ENTREPRENEUR_API_KEY')
    url = (os.getenv('ENTREPRENEUR_API_URL') or DEFAULT_URL).rstrip('/') + '/' + tax_id
    req = urllib.request.Request(url, headers={'accept': 'application/json', 'X-API-Key': key})
    try:
        with urllib.request.urlopen(req, timeout=float(os.getenv('ENTREPRENEUR_TIMEOUT', '5'))) as r:
            data = json.load(r).get('data') or {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        raise
    return full_name(data), clean_address(data.get('address'))


def lookup(tax_id):
    """(name, address) for a valid tax ID, or None when unknown or the API is off or unreachable."""
    if not tax_id or not os.getenv('ENTREPRENEUR_API_KEY') or not re.fullmatch(r'\d{13}', tax_id):
        return None
    path = _path()
    if path and os.path.exists(path):
        try:
            with _lock, closing(_db(path)) as c:
                hit = _cached(c, tax_id)
            if hit is not None:
                return hit if hit[0] else None
        except sqlite3.Error:
            pass
    try:
        name, addr = _fetch(tax_id)
    except Exception as e:  # network, timeout, bad JSON, 401/5xx: skip this time, try again on the next page
        LOG.warning('entrepreneur lookup failed for %s: %s', tax_id[:4] + '*' * 9, e.__class__.__name__)
        return None
    if path:
        try:
            with _lock, closing(_db(path)) as c, c:
                c.execute('INSERT OR REPLACE INTO entrepreneurs VALUES(?,?,?,?)', (tax_id, name, addr, time.time()))
        except sqlite3.Error:
            LOG.warning('entrepreneur cache write failed', exc_info=True)
    return (name, addr) if name else None
