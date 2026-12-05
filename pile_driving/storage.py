import json
import sqlite3
from contextlib import contextmanager

from . import drive, joint
from .model import Blocked, Invalid, encode

TABLES = drive.TABLES


def dump(value):
    return json.dumps(encode(value), ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class Projection:
    def __init__(self, setup, db=None, fault=None):
        self.setup = setup
        self.id = setup['scenario_id']
        self.mode = setup['mode']
        self.minute = setup['minute']
        self.version = self.sequence = 0
        self.db = db
        self.fault = fault
        self.memory = {table: {} for table in TABLES} if db is None else None

    def put(self, table, key, value):
        if self.db is None:
            if value is None:
                self.memory[table].pop(key, None)
            else:
                self.memory[table][key] = dump(value)
        elif value is None:
            self.db.execute(f'DELETE FROM {table} WHERE scenario_id=? AND entity_id=?', (self.id, key))
        else:
            record = dump(value)
            self.db.execute(f'''INSERT INTO {table} VALUES (?, ?, ?)
                ON CONFLICT(scenario_id, entity_id) DO UPDATE SET data=excluded.data''',
                            (self.id, key, record))
            if self.fault:
                self.fault(table)

    def get(self, table, key):
        if self.db is None:
            record = self.memory[table].get(key)
        else:
            row = self.db.execute(f'SELECT data FROM {table} WHERE scenario_id=? AND entity_id=?',
                                  (self.id, key)).fetchone()
            record = row[0] if row else None
        return json.loads(record) if record is not None else None

    def rows(self, table):
        rows = (self.memory[table].items() if self.db is None else self.db.execute(
            f'SELECT entity_id, data FROM {table} WHERE scenario_id=? ORDER BY entity_id', (self.id,)))
        return {key: json.loads(value) for key, value in rows}

    def active(self, table):
        return next(row for row in self.rows(table).values() if row['status'] != 'RETIRED')

    def advance(self, event, sequence):
        self.minute = event['minute']
        self.version += 1
        self.sequence = sequence

    def metadata(self):
        return dict(scenario_id=self.id, mode=self.mode, minute=self.minute,
                    version=self.version, sequence=self.sequence)


def accepted(state, event, result, receipt=''):
    return dict(state.metadata(), status='ACCEPTED', fact_id=event['fact_id'],
                result=encode(result), receipt=receipt, units=drive.UNITS)


class Store:
    def __init__(self, path, fault=None):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.execute('PRAGMA foreign_keys=ON')
        self.fault = fault

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    @contextmanager
    def transaction(self, write=True):
        self.db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def init(self):
        with self.transaction():
            self.db.execute('''CREATE TABLE IF NOT EXISTS scenarios (
                id TEXT PRIMARY KEY, seed TEXT NOT NULL, minute INTEGER NOT NULL,
                version INTEGER NOT NULL, sequence INTEGER NOT NULL)''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS events (
                sequence INTEGER PRIMARY KEY, scenario_id TEXT NOT NULL REFERENCES scenarios(id),
                fact_id TEXT NOT NULL, command TEXT NOT NULL, payload TEXT NOT NULL,
                response TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '',
                UNIQUE(scenario_id, fact_id))''')
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(events)')}
            if 'receipt' not in columns:
                self.db.execute("ALTER TABLE events ADD COLUMN receipt TEXT NOT NULL DEFAULT ''")
            self.db.execute('''CREATE TABLE IF NOT EXISTS requests (
                scenario_id TEXT NOT NULL REFERENCES scenarios(id), request_id TEXT NOT NULL,
                command TEXT NOT NULL, payload TEXT NOT NULL, code INTEGER NOT NULL, response TEXT NOT NULL,
                PRIMARY KEY(scenario_id, request_id))''')
            for table in TABLES:
                self.db.execute(f'''CREATE TABLE IF NOT EXISTS {table} (
                    scenario_id TEXT NOT NULL REFERENCES scenarios(id), entity_id TEXT NOT NULL,
                    data TEXT NOT NULL, PRIMARY KEY(scenario_id, entity_id))''')

    def seed(self, raw):
        batch = raw if isinstance(raw, list) else [raw]
        if not batch:
            raise Invalid('EMPTY_SEED')
        setups = [drive.seed(item) for item in batch]
        with self.transaction():
            for setup in setups:
                key, payload = setup['scenario_id'], dump(setup)
                existing = self.db.execute('SELECT seed FROM scenarios WHERE id=?', (key,)).fetchone()
                if existing:
                    if existing[0] != payload:
                        raise Invalid('SEED_CONFLICT')
                    continue
                self.db.execute('INSERT INTO scenarios VALUES (?, ?, ?, 0, 0)', (key, payload, setup['minute']))
                drive.initialize(Projection(setup, self.db), setup)
        return [setup['scenario_id'] for setup in setups]

    def load(self, key):
        row = self.db.execute('SELECT seed, minute, version, sequence FROM scenarios WHERE id=?',
                              (key,)).fetchone()
        if not row:
            raise Invalid('UNKNOWN_SCENARIO')
        setup = json.loads(row[0])
        state = Projection(setup, self.db, self.fault)
        state.minute, state.version, state.sequence = row[1:]
        return setup, state

    def submit(self, command, raw):
        event = encode(drive.normalize(command, raw))
        key, request, fact = (event[k] for k in ('scenario_id', 'request_id', 'fact_id'))
        payload = dump(event)
        business = dump({k: v for k, v in event.items() if k not in ('request_id', 'expected_version')})
        with self.transaction():
            _, state = self.load(key)
            previous = self.db.execute('''SELECT command, payload, code, response FROM requests
                WHERE scenario_id=? AND request_id=?''', (key, request)).fetchone()
            if previous:
                if previous[:2] != (command, payload):
                    raise Invalid('REQUEST_CONFLICT')
                return previous[2], json.loads(previous[3])
            existing = self.db.execute('''SELECT command, payload, response, receipt FROM events
                WHERE scenario_id=? AND fact_id=?''', (key, fact)).fetchone()
            if existing:
                if existing[:2] != (command, business):
                    raise Invalid('FACT_CONFLICT')
                code, response, receipt = 0, existing[2], existing[3]
            elif command == 'drive.update':
                try:
                    result = drive.execute(state, command, event)
                except Blocked as error:
                    return 2, json.loads(dump(dict(state.metadata(), status='REJECTED',
                                                   reason=str(error))))
                return 0, json.loads(dump(dict(state.metadata(), status='PREDICTED',
                                               result=encode(result), receipt='',
                                               units=drive.UNITS)))
            else:
                if event['expected_version'] != state.version:
                    raise Invalid('VERSION_CONFLICT')
                if event['minute'] < state.minute:
                    raise Invalid('TIME_REVERSED')

                self.db.execute('SAVEPOINT business')
                try:
                    result = drive.execute(state, command, event)
                except Blocked as error:
                    self.db.execute('ROLLBACK TO business')
                    code, response = 2, dump(dict(state.metadata(), status='REJECTED', reason=str(error)))
                else:
                    cursor = self.db.execute('''INSERT INTO events (scenario_id, fact_id, command, payload, response, receipt)
                                              VALUES (?, ?, ?, ?, '', '')''', (key, fact, command, business))
                    state.advance(event, cursor.lastrowid)
                    receipt = drive.receipt_event(command, event, result)
                    code, response = 0, dump(accepted(state, event, result, receipt))
                    self.db.execute('UPDATE events SET response=?, receipt=? WHERE sequence=?',
                                    (response, receipt, state.sequence))
                    self.db.execute('UPDATE scenarios SET minute=?, version=?, sequence=? WHERE id=?',
                                    (state.minute, state.version, state.sequence, key))
                self.db.execute('RELEASE business')
            self.db.execute('INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?)',
                            (key, request, command, payload, code, response))
            return code, json.loads(response)

    def replay(self, setup, cutoff=None):
        state = Projection(setup)
        drive.initialize(state, setup)
        rows = self.db.execute('''SELECT sequence, fact_id, command, payload, response, receipt FROM events
            WHERE scenario_id=? AND (? IS NULL OR sequence<=?) ORDER BY sequence''', (state.id, cutoff, cutoff))
        for sequence, fact, command, payload, response, stored in rows:
            try:
                event = json.loads(payload)
                if event['scenario_id'] != state.id or event['fact_id'] != fact:
                    raise Invalid('EVENT_ID_MISMATCH')
                normalized = drive.normalize(command, dict(event, request_id='audit', expected_version=state.version))
                if dump({key: value for key, value in normalized.items()
                         if key not in ('request_id', 'expected_version')}) != payload:
                    raise Invalid('EVENT_NOT_CANONICAL')
                if event['minute'] < state.minute:
                    raise Invalid('TIME_REVERSED')
                result = drive.execute(state, command, event)
                receipt = drive.receipt_event(command, event, result)
            except (Blocked, Invalid, KeyError, ValueError) as error:
                return state, dict(table='events', key=sequence, reason=str(error))
            state.advance(event, sequence)
            if dump(accepted(state, event, result, receipt)) != response:
                return state, dict(table='events', key=sequence, field='response')
            if receipt != stored:
                return state, dict(table='events', key=sequence, field='receipt')
        return state, None

    def audit(self, key):
        with self.transaction(write=False):
            setup, actual = self.load(key)
            expected, difference = self.replay(setup)
            if difference is None and expected.metadata() != actual.metadata():
                difference = dict(table='scenarios', key=key, expected=expected.metadata(), actual=actual.metadata())
            if difference is None:
                for table in TABLES:
                    left, right = expected.rows(table), actual.rows(table)
                    for entity in sorted(left.keys() | right.keys()):
                        if left.get(entity) != right.get(entity):
                            difference = dict(table=table, key=entity, expected=left.get(entity), actual=right.get(entity))
                            break
                    if difference:
                        break
            return dict(actual.metadata(), status='DIVERGED' if difference else 'OK', difference=difference)

    def forecast(self, key, raw):
        with self.transaction(write=False):
            setup, state = self.load(key)
            return encode(dict(state.metadata(), units=drive.UNITS, **drive.forecast_view(state, raw)))

    def query(self, key, group, sequence=None, at=None, assess=False, policy=None):
        with self.transaction(write=False):
            setup, state = self.load(key)
            if group != state.mode and state.mode != 'drive':
                raise Invalid('MODE_MISMATCH')
            if sequence is not None:
                if sequence and self.db.execute('SELECT 1 FROM events WHERE sequence=?', (sequence,)).fetchone() is None:
                    raise Invalid('UNKNOWN_SEQUENCE')
                state, difference = self.replay(setup, sequence)
                if difference:
                    raise Invalid('HISTORY_DIVERGED')
            if group == 'reconcile':
                return encode(dict(state.metadata(), units=drive.UNITS, **drive.reconcile_view(state, policy)))
            if assess:
                at = state.minute if at is None else at
                if at < state.minute:
                    raise Invalid('ASSESS_TIME_REVERSED')
                return encode(dict(state.metadata(), units=drive.UNITS, **joint.assess(state, at)))
            groups = dict(hammer=TABLES[:3], soil=TABLES[3:10], joint=TABLES[10:17], drive=TABLES)
            return dict(state.metadata(), source_id=setup['source_id'], units=drive.UNITS,
                        projection={table: state.rows(table) for table in groups[group]})
