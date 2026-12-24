"""History of entrepreneur lookups that found nothing (admin "ผู้ประกอบการที่ค้นไม่เจอ").

One row per (tax ID, name): the same party looked up again raises `seen` and `last_seen`. Statuses kept:
not_found, many (a name with several companies), name_mismatch (the tax ID belongs to another name). A
personal ID or a name with a person's title is marked person=1 (the registry holds juristic persons only).
A row is marked resolved when a later lookup of that tax ID (or name) finds the company. Stored next to the
customer registry (V2_REGISTRY_DB / customers.sqlite); V2_ENTREPRENEUR_MISSES=0 turns it off.
"""
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import closing

LOG = logging.getLogger(__name__)
_lock = threading.Lock()
STATUSES = ('not_found', 'many', 'name_mismatch')
PERSON_TITLE = re.compile(r'^\s*(นาย|นางสาว|นาง|คุณ|น\.ส\.|ด\.ช\.|ด\.ญ\.|mr\.?|mrs\.?|ms\.?|miss)(?=\s|[ก-๙])', re.I)


def _path():
    if os.getenv('V2_ENTREPRENEUR_MISSES', '1') == '0':
        return None
    from .v2_registry import _path as registry_path
    return registry_path()


def _db(path):
    c = sqlite3.connect(path, timeout=10)
    c.execute('''CREATE TABLE IF NOT EXISTS entrepreneur_misses(
        tax_id TEXT NOT NULL DEFAULT '', name_key TEXT NOT NULL DEFAULT '', name TEXT, status TEXT, note TEXT,
        source TEXT, user TEXT, person INTEGER, seen INTEGER, first_seen REAL, last_seen REAL, resolved_at REAL,
        PRIMARY KEY(tax_id, name_key))''')
    return c


def _name_key(name):
    from .v2_entrepreneur import _core
    return _core(name or '')[:120]


def is_person(tax_id, name):
    return bool((tax_id and tax_id[0] in '12345678') or (name and PERSON_TITLE.match(name)))


def record(tax_id, name, status, note=None, source=None, user=None):
    """Remember a lookup that found nothing. Never raises."""
    path = _path()
    tax_id = re.sub(r'\D', '', tax_id or '')[:13]
    name = re.sub(r'\s+', ' ', name or '').strip()[:300] or None
    if not path or status not in STATUSES or not (tax_id or name):
        return
    key, now = (_name_key(name) if not tax_id else ''), time.time()
    try:
        with _lock, closing(_db(path)) as c, c:
            c.execute('''INSERT INTO entrepreneur_misses VALUES(?,?,?,?,?,?,?,?,1,?,?,NULL)
                ON CONFLICT(tax_id, name_key) DO UPDATE SET seen=seen+1, last_seen=excluded.last_seen,
                status=excluded.status, note=COALESCE(excluded.note, note), name=COALESCE(excluded.name, name),
                source=COALESCE(excluded.source, source), user=COALESCE(excluded.user, user), resolved_at=NULL''',
                      (tax_id, key, name, status, (note or '')[:300] or None, (source or '')[:80] or None,
                       (user or '')[:80] or None, int(is_person(tax_id, name)), now, now))
    except sqlite3.Error:
        LOG.warning('entrepreneur miss write failed', exc_info=True)


def resolve(tax_id=None, name=None):
    """A later lookup found the company: mark its open rows resolved. Never raises."""
    path = _path()
    if not path or not os.path.exists(path) or not (tax_id or name):
        return
    try:
        with _lock, closing(_db(path)) as c, c:
            if tax_id:
                c.execute('UPDATE entrepreneur_misses SET resolved_at=? WHERE tax_id=? AND resolved_at IS NULL', (time.time(), tax_id))
            if name and (k := _name_key(name)):
                c.execute("UPDATE entrepreneur_misses SET resolved_at=? WHERE tax_id='' AND name_key=? AND resolved_at IS NULL", (time.time(), k))
    except sqlite3.Error:
        LOG.warning('entrepreneur miss resolve failed', exc_info=True)


def listing(date_from=None, date_to=None, status=None, source=None, q=None, person=None, resolved=False, limit=100, offset=0):
    """{'total', 'items'} newest first. Dates are YYYY-MM-DD (Asia/Bangkok days) on last_seen."""
    path = _path()
    if not path or not os.path.exists(path):
        return {'total': 0, 'items': []}
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=7))
    day = lambda d: datetime.strptime(d, '%Y-%m-%d').replace(tzinfo=tz).timestamp()
    where, args = [], []
    if date_from:
        where.append('last_seen >= ?'); args.append(day(date_from))
    if date_to:
        where.append('last_seen < ?'); args.append(day(date_to) + 86400)
    if status:
        where.append('status = ?'); args.append(status)
    if source:
        where.append('source LIKE ?'); args.append(f'%{source}%')
    if q:
        where.append('(tax_id LIKE ? OR name LIKE ?)'); args += [f'%{q}%', f'%{q}%']
    if person is not None:
        where.append('person = ?'); args.append(int(person))
    if not resolved:
        where.append('resolved_at IS NULL')
    sql = ' WHERE ' + ' AND '.join(where) if where else ''
    iso = lambda t: datetime.fromtimestamp(t, tz).isoformat(timespec='seconds') if t else None
    with _lock, closing(_db(path)) as c:
        total = c.execute(f'SELECT COUNT(*) FROM entrepreneur_misses{sql}', args).fetchone()[0]
        rows = c.execute(f'''SELECT tax_id, name, status, note, source, user, person, seen, first_seen, last_seen, resolved_at
            FROM entrepreneur_misses{sql} ORDER BY last_seen DESC LIMIT ? OFFSET ?''', args + [limit, offset]).fetchall()
    keys = ('tax_id', 'name', 'status', 'note', 'source', 'user', 'person', 'seen', 'first_seen', 'last_seen', 'resolved_at')
    items = []
    for r in rows:
        d = dict(zip(keys, r))
        d['tax_id'] = d['tax_id'] or None
        d['person'] = bool(d['person'])
        for k in ('first_seen', 'last_seen', 'resolved_at'):
            d[k] = iso(d[k])
        items.append(d)
    return {'total': total, 'items': items}
