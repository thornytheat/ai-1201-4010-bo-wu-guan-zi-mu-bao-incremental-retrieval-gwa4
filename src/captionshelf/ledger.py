from contextlib import contextmanager
from pathlib import Path
import sqlite3
import json

from .domain import SubtitleView, InputError, RevisionConflict, CaptionRevision, canonical, fingerprint, integer, object_value
from .screening_handoff.contracts import QuotaExceeded


class RightsRegister:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS editions (
                    id INTEGER PRIMARY KEY, effective INTEGER NOT NULL,
                    digest TEXT NOT NULL, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS activations (
                    cursor INTEGER PRIMARY KEY, at INTEGER NOT NULL,
                    edition INTEGER NOT NULL REFERENCES editions(id), operation TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS activation_clock ON activations(at, cursor);
                CREATE TABLE IF NOT EXISTS receipts (
                    actor TEXT NOT NULL, request TEXT NOT NULL, cursor INTEGER NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(actor, request, cursor));
                CREATE TABLE IF NOT EXISTS conversations (
                    actor TEXT NOT NULL, session TEXT NOT NULL, cursor INTEGER NOT NULL,
                    turn INTEGER NOT NULL, visibility TEXT NOT NULL, anchor TEXT NOT NULL,
                    PRIMARY KEY(actor, session));
                CREATE TABLE IF NOT EXISTS device_checkouts (
                    screening TEXT NOT NULL, licence TEXT NOT NULL, device TEXT NOT NULL,
                    actor TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                    receipt TEXT NOT NULL, PRIMARY KEY(screening, licence, device));
                CREATE INDEX IF NOT EXISTS checkout_licence ON device_checkouts(licence, expires_at);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def latest(db):
        return db.execute('SELECT cursor,at,edition FROM activations ORDER BY cursor DESC LIMIT 1').fetchone()

    @staticmethod
    def _check_head(head, expected, effective):
        actual = head[0] if head else 0
        if actual != expected:
            raise RevisionConflict(f'expected cursor {expected}, current {actual}')
        if head and effective < head[1]:
            raise InputError('activation cannot move back in time')
        return actual + 1

    def _write(self, expected, at, operation, alter):
        integer(expected, 'expected_cursor')
        integer(at, 'effective')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            head = self.latest(db)
            cursor = self._check_head(head, expected, at)
            current = self._edition(db, head[2]) if head else None
            generation, digest, data = alter(db, current)
            db.execute('INSERT INTO activations VALUES (?,?,?,?)', (cursor, at, generation, operation))
        return SubtitleView(CaptionRevision(cursor, generation, digest), data)

    @staticmethod
    def _edition(db, version):
        item = db.execute('SELECT id,digest,body,effective FROM editions WHERE id=?', (version,)).fetchone()
        if item is None:
            raise InputError('unknown edition')
        return item[0], item[1], json.loads(item[2]), item[3]

    def publish(self, expected, at, mutate):
        def apply(db, parent):
            data = object_value(mutate(parent[2] if parent else {}), 'edition')
            try:
                digest, body = fingerprint(data), canonical(data)
            except (TypeError, ValueError) as problem:
                raise InputError('edition contains non-JSON values') from problem
            inserted = db.execute('INSERT INTO editions(effective,digest,body) VALUES (?,?,?)', (at, digest, body))
            return inserted.lastrowid, digest, data
        return self._write(expected, at, 'publish', apply)

    def rollback(self, expected, at, target):
        integer(target, 'generation', 1)

        def restore(db, parent):
            generation, digest, data, created = self._edition(db, target)
            if created > at or parent is None:
                raise InputError('edition not yet available')
            return generation, digest, data
        return self._write(expected, at, 'restore', restore)

    def frame(self, as_of):
        with self.connect() as db:
            db.execute('BEGIN')
            active = self.latest(db)
            selection = db.execute('SELECT cursor,edition FROM activations WHERE at<=? ORDER BY at DESC,cursor DESC LIMIT 1',
                                   (as_of,)).fetchone()
            if selection is None:
                return SubtitleView(CaptionRevision(0, 0, fingerprint({})), {}), active[0] if active else 0
            version, digest, data, _ = self._edition(db, selection[1])
            return SubtitleView(CaptionRevision(selection[0], version, digest), data), active[0]

    def status(self):
        with self.connect() as db:
            current = self.latest(db)
        return {'status':'ready', 'cursor':current[0] if current else 0,
                'generation':current[2] if current else 0, 'effective':current[1] if current else None}

    def timeline(self):
        with self.connect() as db:
            return [dict(zip(('cursor','at','generation','operation'), row)) for row in db.execute(
                'SELECT cursor,at,edition,operation FROM activations ORDER BY cursor DESC LIMIT 50')]

    def contextual_hint(self, actor, session, turn, cursor, visibility):
        if not session:
            return ''
        with self.connect() as db:
            row = db.execute('SELECT cursor,turn,visibility,anchor FROM conversations WHERE actor=? AND session=?',
                             (actor, session)).fetchone()
        if row and row[:3] == (cursor, turn - 1, visibility):
            return row[3]
        return ''

    def record(self, actor, request, subtitle_release, reply, conversation=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT body FROM receipts WHERE actor=? AND request=? AND cursor=?',
                                  (actor, request, subtitle_release.cursor)).fetchone()
            if existing:
                return json.loads(existing[0])
            payload = canonical(reply)
            db.execute('INSERT INTO receipts VALUES (?,?,?,?)', (actor, request, subtitle_release.cursor, payload))
            if conversation:
                latest = self.latest(db)
                if not latest or latest[0] != subtitle_release.cursor:
                    return json.loads(payload)
                session, turn, visibility, anchor = conversation
                db.execute('''INSERT INTO conversations VALUES (?,?,?,?,?,?)
                    ON CONFLICT(actor,session) DO UPDATE SET cursor=excluded.cursor, turn=excluded.turn,
                        visibility=excluded.visibility, anchor=excluded.anchor
                    WHERE (excluded.cursor > conversations.cursor) OR
                          (excluded.cursor = conversations.cursor AND excluded.turn > conversations.turn)''',
                           (actor, session, subtitle_release.cursor, turn, visibility, anchor))
        return json.loads(payload)

    def reserve_devices(self, screening, actor, plan, quota_table, now, receipt_id, ttl=86400):
        """Atomically reserve one device per handoff item under each licence quota.

        Concurrent screenings sharing a licence are serialised by the write
        transaction; a request that would exceed a licence's seat count is refused.
        Re-issuing the same screening replaces its previous reservations.
        """
        screening = str(screening)
        if not screening:
            raise InputError('screening id required for device reservation')
        ttl = integer(ttl, 'reservation ttl', 1, 1000000)
        demand = {}
        for item in plan.items:
            demand.setdefault(item['license'], []).append(item)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM device_checkouts WHERE expires_at <= ?', (now,))
            # Re-issuing the same screening releases its earlier seats first.
            db.execute('DELETE FROM device_checkouts WHERE screening=?', (screening,))
            reservations = []
            for licence, entries in demand.items():
                if licence not in quota_table:
                    continue  # Licences without a declared quota are unconstrained.
                cap = integer(quota_table[licence], f'licence quota {licence}', 0, 100000)
                active = db.execute(
                    'SELECT COUNT(*) FROM device_checkouts WHERE licence=? AND expires_at > ?',
                    (licence, now)).fetchone()[0]
                wanted = len(entries)
                if active + wanted > cap:
                    raise QuotaExceeded(
                        f'licence {licence}: {active} active plus {wanted} requested exceeds quota {cap}')
                for ordinal, _item in enumerate(entries, 1):
                    device = f'{screening}:{licence}:{ordinal}'
                    reservations.append((screening, licence, device, actor, now, now + ttl, receipt_id))
            db.executemany('INSERT INTO device_checkouts VALUES (?,?,?,?,?,?,?)', reservations)
            return self._checkout_snapshot(db, now)

    def release_devices(self, screening, now):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            removed = db.execute('DELETE FROM device_checkouts WHERE screening=?', (screening,)).rowcount
        return {'screening': screening, 'released': removed, **self.checkout_overview(now)}

    @staticmethod
    def _checkout_snapshot(db, now):
        rows = db.execute(
            '''SELECT licence, COUNT(*) FROM device_checkouts WHERE expires_at > ?
               GROUP BY licence ORDER BY licence''', (now,)).fetchall()
        return {'active_by_licence': dict(rows)}

    def checkout_overview(self, now):
        with self.connect() as db:
            snapshot = self._checkout_snapshot(db, now)
            detail = db.execute(
                '''SELECT screening, licence, device, actor, created_at, expires_at
                   FROM device_checkouts WHERE expires_at > ?
                   ORDER BY licence, screening, device''', (now,)).fetchall()
        snapshot['checkouts'] = [dict(zip(('screening', 'licence', 'device', 'actor',
                                           'created_at', 'expires_at'), row)) for row in detail]
        return snapshot
