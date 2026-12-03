# store: conversation logging per participant

run the command

```
python main.py --host <ip> --auth_key <key> --gui --interaction --log-db conversations.db
```

Before anything connects, the console asks:

```
Participant ID for this session: P07
Logging participant P07 to conversations.db
```

Or give it on the command line: `--participant P07`. An empty ID is not accepted. If the
ID already has a session in the file, you are asked to confirm, so a typo or a forgotten
change between participants does not silently merge two people.

## The unit: a session

A **session** is one program run with one participant. **Run the program once per
participant**: stop it (Ctrl+C) after each person and start it again with the next ID.
Everything logged during the run carries the `session_id`, and the session row holds the
`participant_id`.

**Experiment mode** (`--experiment`, see `experiment/README.md`) is the one exception: the
ID is given with `--participant` (no console question), and the experimenter's `next <ID>`
ends the current session and starts a new one for the next participant in the same run.
So there it is still one session per participant, but not one per run.

Only conversation data is stored: what was said and technical events. No audio, no camera
frames, no distance or tracking data, no state transitions.

## Tables

| Table | One row per | Main columns |
|---|---|---|
| `sessions` | program run = participant | `participant_id`, `started_at`, `ended_at`, `model`, `scenario`, `system_prompt`, `condition` (experiment) |
| `messages` | thing said | `role` (`user`/`robot`), `text`, `source`, `mode`, `emotion`, `latency_ms`, `raw_text`, `interrupted`, `question`, `round` (experiment) |
| `events` | technical event | `type`, `detail` (skips, rate limits, errors, silence prompts, behaviour changes, filler, ...) |

`messages` and `events` have `session_id`, `t` (seconds since the session started) and
`ts` (UTC, milliseconds).

`messages.source` says where a line came from: `asr` (what the participant said),
`opening`, `reply`, `cue` (the line after a mode switch), `filler` ("Hmm..."),
`silence_prompt`, `summon` (lines spoken while summoning, `--interaction`), `system`.
The experiment adds `intro`, `question`, `transition`, `skip`, `repeat_request`, `repeat`,
`repeat_limit`, `closing` and `welcome_back`, and fills `sessions.condition` (`normal` /
`golem`), `messages.question` (`Q1`...) and `messages.round` (0 = the question, 1..N = the
answer number). These columns are empty outside the experiment.

`messages.latency_ms` is set on `reply` lines only: the time from the end of the
participant's speech until the robot starts to answer.

With `--interaction` the Golem may wake, rest and wake again during one run; that is
still one session. `events` rows with `type = 'session'` mark where each conversation
inside the run starts.

## Example queries

```sql
-- all participants
SELECT id, participant_id, started_at, ended_at FROM sessions;

-- one participant's conversation as a timeline
SELECT m.t, m.role, m.source, m.text
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE s.participant_id = 'P07'
 ORDER BY m.id;

-- turns and response times per participant
SELECT s.participant_id,
       SUM(m.role = 'user') AS user_turns,
       AVG(CASE WHEN m.source = 'reply' THEN m.latency_ms END) AS avg_latency_ms
  FROM messages m JOIN sessions s ON s.id = m.session_id
 GROUP BY s.participant_id;

-- what went wrong, per participant
SELECT s.participant_id, e.t, e.type, e.detail
  FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type IN ('gemini_error', 'rate_limit', 'tts_failed', 'skipped');
```

Open it with `sqlite3 conversations.db` or any SQLite viewer.

## Using it from code

```python
log = ConversationLog("conversations.db", participant_id="P07")
await log.start_session(model, scenario, system_prompt)   # once per run
# experiment: await log.start_session(..., condition="golem"); log_message(..., question="Q1", round=1)
await log.log_message("robot", text, source="reply", mode="golem", emotion="warm", latency_ms=900)
await log.log_event("silence", "prompt")
await log.end_session()
log.close()
```

- All writes happen on one worker thread, in the order they are called, so they never
  block the conversation loop. Awaiting a call waits until the row is written.
- Writes before `start_session()` are ignored (messages and events need a session).
- A `.db` from an older version is migrated automatically (`participant_id`, `t`,
  `condition`, `question` and `round` are added). Its old `visits`, `perception` and `transitions` tables are kept but no longer
  written. Starting a new file for a study is simpler.

## Test database

```
cd python
python -m store.make_test_db            # creates store/testdata/test_conversations.db
python -m store.make_test_db --force    # rebuild it
```

Three invented participants (P01, P02, P03), each in their own session, written through
the real logger with a fake clock, so the output is identical every time: one summoned
conversation with a slow reply, a filler line and a silence prompt; one with a Gemini
error and a skipped utterance; one that switches mode by voice. Try the example queries
above against it. The `.db` is ignored by git; the script is what is committed.
