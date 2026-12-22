"""SQLite record of every variant ever scored: nothing is tried twice, and
mutator success rates per diff class come from here.

The file is <project.out>/xbx.db (build/xbx/xbx.db unless XBX_OUT says
otherwise). Four tables:

    variant(va, hash, parent, origin, note, t, ok, match, lock, dist, sem, frame, first, error, path)
    code(va, hash, cdist, csem)
    jumps(va, hash, jdist)
    fact(va, key, value, t)

variant keeps the 15 columns the pinned xbx writes by position (`insert into
variant values (15 ?)`), so a ledger the workbench has used still works with
the pinned `xbx diff` / `try`. The code-only measures (metrics.code_vector)
live in tables of their own, keyed like variant. A ledger an earlier workbench
widened with cdist / csem columns is moved back on open.

va is the function's address. ok is 0 when the variant did not compile, and
error then holds the compiler's messages; for a variant that compiled but is
not a match, error holds the Verdict's problems, one per line.
"""
import hashlib, json, os, sqlite3, threading, time

_lock = threading.Lock()
_db = None
_path = None


def path():
    if _path:
        return _path
    from .. import project
    return os.path.join(project.current().out, 'xbx.db')


def use(db_path):
    """Point the ledger at another file (tests; several trees sharing one ledger)."""
    global _db, _path
    with _lock:
        if _db is not None:
            _db.close()
        _db, _path = None, db_path


def db():
    global _db
    if _db is None:
        p = path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        _db = sqlite3.connect(p, check_same_thread=False, timeout=60)
        _db.execute('pragma journal_mode=wal')
        _db.execute('''create table if not exists variant(
            va integer, hash text, parent text, origin text, note text, t real,
            ok integer, match integer, lock integer, dist integer, sem integer, frame integer, first integer,
            error text, path text, primary key (va, hash))''')
        _db.execute('create table if not exists code(va integer, hash text, cdist integer, csem integer, '
                    'primary key (va, hash))')
        _db.execute('create table if not exists jumps(va integer, hash text, jdist integer, primary key (va, hash))')
        _narrow(_db)
        _db.execute('create table if not exists fact(va integer, key text, value text, t real, primary key (va, key))')
    return _db


def _narrow(con):
    """An earlier workbench added cdist / csem to variant itself, after which the pinned xbx's positional
    insert fails ("table variant has 17 columns but 15 values"). Move them to code and drop them."""
    cols = [r[1] for r in con.execute('pragma table_info(variant)')]
    extra = [c for c in ('cdist', 'csem') if c in cols]
    if not extra:
        return
    if len(extra) == 2:
        con.execute('insert or ignore into code select va, hash, cdist, csem from variant where cdist is not null')
    for c in extra:
        con.execute(f'alter table variant drop column {c}')
    con.commit()


def digest(text, salt=''):
    """The key of a variant's text. salt: whatever else decides its score (scorer.salt())."""
    return hashlib.sha1((salt + text).encode('utf-8', 'replace')).hexdigest()[:16]


def get(va, h):
    with _lock:
        r = db().execute('select v.ok, v.match, v.lock, v.dist, v.sem, v.frame, v.first, v.error, c.cdist, c.csem, j.jdist '
                         'from variant v left join code c on c.va = v.va and c.hash = v.hash '
                         'left join jumps j on j.va = v.va and j.hash = v.hash '
                         'where v.va=? and v.hash=?', (va, h)).fetchone()
    if not r:
        return None
    if not r[0]:
        return dict(error=r[7] or 'compile failed', problems=['does not compile'])
    v = dict(match=r[1], lock=r[2], dist=r[3], sem=r[4], frame=r[5], first=r[6],
             problems=r[7].split('\n') if r[7] else [])
    if r[8] is not None:
        v['cdist'], v['csem'] = r[8], r[9]
    if r[10] is not None:
        v['jdist'] = r[10]
    return v


def put(va, h, v, parent=None, origin='', note='', path=None):
    """Records a vector (or {'error': ...}); v['problems'] is kept with it."""
    if 'error' in v:
        why = v.get('error') or 'compile failed'
    else:
        why = '\n'.join(p.replace('\n', ' ') for p in v.get('problems') or ())
    with _lock:
        db().execute('insert or replace into variant (va, hash, parent, origin, note, t, ok, match, lock, dist, sem, '
                     'frame, first, error, path) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (va, h, parent, origin, note, time.time(), 0 if 'error' in v else 1, v.get('match'),
                      v.get('lock'), v.get('dist'), v.get('sem'), v.get('frame'), v.get('first'),
                      why[:2000] or None, path))
        if v.get('cdist') is not None:
            db().execute('insert or replace into code (va, hash, cdist, csem) values (?,?,?,?)',
                         (va, h, v['cdist'], v.get('csem')))
        else:
            db().execute('delete from code where va=? and hash=?', (va, h))
        if v.get('jdist') is not None:
            db().execute('insert or replace into jumps (va, hash, jdist) values (?,?,?)', (va, h, v['jdist']))
        else:
            db().execute('delete from jumps where va=? and hash=?', (va, h))
        db().commit()


def set_path(va, h, path):
    """Records where a variant's text is kept."""
    with _lock:
        db().execute('update variant set path=? where va=? and hash=?', (path, va, h))
        db().commit()


def history(va, limit=40):
    with _lock:
        return db().execute('select hash, origin, note, match, lock, dist, sem, frame, path, t from variant '
                            'where va=? and ok=1 order by match desc, dist, lock limit ?', (va, limit)).fetchall()


def stats(va=None):
    q = 'select origin, count(*), sum(ok), min(dist), min(lock) from variant'
    with _lock:
        return db().execute(q + (' where va=?' if va else '') + ' group by origin', (va,) if va else ()).fetchall()


def set_fact(va, key, value):
    with _lock:
        db().execute('insert or replace into fact values (?,?,?,?)', (va, key, json.dumps(value), time.time()))
        db().commit()


def fact(va, key, default=None):
    with _lock:
        r = db().execute('select value from fact where va=? and key=?', (va, key)).fetchone()
    return json.loads(r[0]) if r else default
