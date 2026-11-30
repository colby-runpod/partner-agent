"""Transport-only durable state. No intake tables or business decisions."""
import contextlib
import fcntl
import json
import os
import sqlite3


class State:
    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS delivery (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        self.db.commit()

    @contextlib.contextmanager
    def exclusive(self):
        with open(self.path + '.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield self

    def get(self, key):
        row = self.db.execute('SELECT data FROM delivery WHERE id=?', (key,)).fetchone()
        return json.loads(row[0]) if row else {}

    def put(self, key, data):
        with self.db:
            self.db.execute('INSERT INTO delivery VALUES (?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data',
                            (key, json.dumps(data)))

    def check(self):
        self.db.execute('SELECT 1')


class PostgresState:
    """One owning session; never reconnect silently after losing the send lock."""
    def __init__(self, settings, namespace):
        import psycopg
        self.db = psycopg.connect(**settings, autocommit=True)
        self.namespace = namespace
        self.db.execute('SELECT id,data FROM partner_agent.posting_delivery LIMIT 0')

    @contextlib.contextmanager
    def exclusive(self):
        acquired = self.db.execute('SELECT pg_try_advisory_lock(7372045719)').fetchone()[0]
        if not acquired:
            raise RuntimeError('Another posting worker owns delivery')
        try:
            yield self
        finally:
            self.db.close()

    def get(self, key):
        row = self.db.execute('SELECT data FROM partner_agent.posting_delivery WHERE namespace=%s AND id=%s',
                              (self.namespace, key)).fetchone()
        return json.loads(row[0]) if row else {}

    def put(self, key, data):
        self.db.execute('''INSERT INTO partner_agent.posting_delivery(namespace,id,data) VALUES (%s,%s,%s)
            ON CONFLICT(namespace,id) DO UPDATE SET data=EXCLUDED.data''',
                        (self.namespace, key, json.dumps(data)))

    def check(self):
        self.db.execute('SELECT 1')


def configured():
    backend = os.environ.get('POSTING_STORAGE', 'postgres')
    if backend == 'sqlite':
        return State(os.environ['POSTING_STATE_PATH'])
    if backend != 'postgres':
        raise ValueError('Unknown POSTING_STORAGE')
    cred = json.loads(os.environ['RUNTIME_CREDENTIAL'])
    if cred['username'] != 'agent_runtime':
        raise ValueError('Restricted database runtime identity required')
    return PostgresState(dict(host=os.environ['DB_HOST'], dbname='partneragent',
                             user=cred['username'], password=cred['password'], sslmode='verify-full',
                             sslrootcert=os.environ.get('DB_SSL_ROOT_CERT', '/app/rds-ca.pem'),
                             connect_timeout=15), 'team-partner-posting-v1')
