"""SQLite log of the conversation (text only: no audio, no images, no perception data).

The unit of analysis is a SESSION: one program run, with one participant. The
participant ID is typed in the console at startup (or given with --participant),
so every row can be traced to one participant without guessing from robot-side
tracking IDs. Run the program once per participant.

    sessions     one per program run: participant_id, started_at, ended_at, model, scenario, system_prompt
                 (experiment: one per participant, also after `next <ID>`; plus condition)
    messages     what was said: user (asr) and robot (opening, reply, filler, summon, ...)
    events       technical events: skips, rate limits, errors, silence prompts, behaviour changes, ...

Rows in messages and events carry session_id and t (seconds since the session
started), so "how long after the start did the robot speak" is a subtraction.

Example queries:
    -- one participant's conversation as a timeline
    SELECT m.t, m.role, m.text FROM messages m JOIN sessions s ON s.id = m.session_id
     WHERE s.participant_id = 'P07' ORDER BY m.id;
    -- response times per participant
    SELECT s.participant_id, AVG(m.latency_ms) FROM messages m JOIN sessions s ON s.id = m.session_id
     WHERE m.source = 'reply' GROUP BY s.participant_id;

All writes go through one worker thread, in the order they are called, so they never
block the conversation loop and never overlap. The log contains transcripts of real
people: keep the .db file out of git and tell participants they are being recorded.
"""
import asyncio
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    model TEXT,
    scenario TEXT,
    system_prompt TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    t REAL,
    ts TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'robot')),
    text TEXT NOT NULL,
    source TEXT,
    mode TEXT,
    emotion TEXT,
    latency_ms INTEGER,
    raw_text TEXT,
    interrupted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    t REAL,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    detail TEXT
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_sessions_participant ON sessions(participant_id);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, id);
"""

# Columns added after the first version: older .db files get them via ALTER TABLE.
# (Tables from the visit-based version - visits, perception, transitions - are left
# untouched in old files and are no longer written.)
ADDED_COLUMNS = {
    "sessions": {"participant_id": "TEXT",
                 "condition": "TEXT"},                       # experiment: normal | golem
    "messages": {"t": "REAL", "source": "TEXT", "mode": "TEXT", "emotion": "TEXT",
                 "latency_ms": "INTEGER", "raw_text": "TEXT",
                 "question": "TEXT", "round": "INTEGER"},    # experiment: "Q1", answer number
    "events": {"t": "REAL"},
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ConversationLog:
    def __init__(self, path: str = "conversations.db", participant_id: str | None = None,
                 clock=time.monotonic):
        self.path = path
        self.participant_id = participant_id
        self.clock = clock
        self.session_id: int | None = None
        self._t0: float = 0.0
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="convlog")
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._migrate()
        self._db.executescript(INDEXES)
        self._db.commit()

    def _migrate(self):
        for table, columns in ADDED_COLUMNS.items():
            have = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in have:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

    def sessions_for(self, participant_id: str) -> int:
        """How many sessions this file already has for a participant (to catch a reused ID)."""
        return self._db.execute("SELECT COUNT(*) FROM sessions WHERE participant_id = ?",
                                (participant_id,)).fetchone()[0]

    # ---- plumbing ----

    def _run(self, sql: str, params: tuple = ()) -> int:
        cur = self._db.execute(sql, params)
        self._db.commit()
        return cur.lastrowid

    def _submit(self, sql: str, params: tuple = ()):
        """Queue a write without waiting. Writes run in the order they were queued."""
        return self._pool.submit(self._run, sql, params)

    async def _exec(self, sql: str, params: tuple = ()) -> int:
        return await asyncio.wrap_future(self._submit(sql, params))

    def _t(self) -> float:
        return round(self.clock() - self._t0, 3)

    # ---- session = program run = one participant ----

    async def start_session(self, model: str, scenario: str, system_prompt: str, *,
                            condition: str | None = None) -> int:
        """Start a session for self.participant_id. condition: experiment group (normal | golem)."""
        self._t0 = self.clock()
        self.session_id = await self._exec(
            "INSERT INTO sessions(participant_id, started_at, model, scenario, system_prompt, condition)"
            " VALUES (?,?,?,?,?,?)",
            (self.participant_id, _now(), model, scenario, system_prompt, condition))
        return self.session_id

    async def end_session(self):
        if self.session_id is not None:
            await self._exec("UPDATE sessions SET ended_at=? WHERE id=?", (_now(), self.session_id))

    # ---- conversation ----

    async def log_message(self, role: str, text: str, interrupted: bool = False, *,
                          source: str | None = None, mode: str | None = None,
                          emotion: str | None = None, latency_ms: int | None = None,
                          raw_text: str | None = None, question: str | None = None,
                          round: int | None = None):
        """source: asr | opening | reply | cue | filler | silence_prompt | summon | system;
        in the experiment also intro | question | transition | skip | repeat_request | repeat |
        repeat_limit | closing | welcome_back.
        latency_ms: from the end of the participant's speech until the robot starts to answer.
        question / round (experiment): e.g. "Q1" and the answer number (0 = the question itself)."""
        text = text.strip()
        if not text or self.session_id is None:
            return
        await self._exec(
            "INSERT INTO messages(session_id, t, ts, role, text, source, mode,"
            " emotion, latency_ms, raw_text, interrupted, question, round)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.session_id, self._t(), _now(), role, text, source, mode,
             emotion, latency_ms, raw_text, int(interrupted), question, round))

    async def log_event(self, type_: str, detail: str = ""):
        if self.session_id is None:
            return
        await self._exec(
            "INSERT INTO events(session_id, t, ts, type, detail) VALUES (?,?,?,?,?)",
            (self.session_id, self._t(), _now(), type_, detail))

    def close(self):
        self._pool.shutdown(wait=True)
        self._db.close()
