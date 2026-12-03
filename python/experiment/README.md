# Experiment mode (`--experiment`)

A short, fixed-question interview with two conditions, **normal** and **golem**.
The lab demo (`python main.py` without `--experiment`) is unchanged.

```
cd python
python main.py --experiment normal --participant P01 --log-db study.db
python main.py --experiment golem  --participant P02 --log-db study.db
```

`--experiment` turns on `--gui` and `--interaction`. Other options: `--rounds N` (answers
per question, default 3), `--host`, `--enter-distance` / `--exit-distance` (default 1.2 /
1.5 m), `--model`, `--debug`, `--debug-ui`. `--scenario`, `--prompt`, `--golem-face` and
`--no-vision` are refused in this mode. Keep **one** `--log-db` file for the whole study.

All texts (introduction, questions, closing, prompts, skip words, Gemini prompt, LED
colours) are in [`script.py`](script.py). Edit that file only.

## What differs between the conditions

Exactly three things (checked by `test_experiment.py`):

| | normal | golem |
|---|---|---|
| Introduction, 1st sentence | "Hello. I'm a companion robot here listening to you. Let's talk about your recent life and feelings." | "Hello. I'm a mythical artificial being here listening to you. Tell me anything about your recent life and feelings." |
| Waking up | no summoning: the far zone does nothing; walking into the interaction zone wakes the robot | summoning ritual: far zone ≥ 1.5 s → SUMMONING (half-open eyes, up to two summon lines, below) → interaction zone → awake |
| LED | white breathing light, dim white while asleep | purple breathing light, dim purple while asleep |

**Summon lines (golem only).** "Traveller... come closer." when the participant has stood
1.5 s in the far zone, then "Step nearer... and be heard." 10 s later if they are still in
the far zone. They avoid the first person and the word "Golem". Change them in
`SUMMON_LINES` in `script.py` (the lab demo keeps its own lines in `interaction/controller.py`).

Everything else is the same: the robot's startup voice (not the golem male voice), the
startup face, the expressions, the 2nd introduction sentence, the Gemini system prompt,
questions, follow-up rules, closing, filler ("Hmm...") and fallbacks. There is no
clothing comment. The camera stream is not started (the distance comes from Furhat's user
tracking) and no image is sent to Gemini.

## Interview flow

```
wake up -> introduction (2 fixed sentences)
for each question in script.QUESTIONS:
    the robot reads the question
    answer 1 .. rounds-1  -> Gemini: one sentence reflecting the answer + one gentle follow-up question
    answer rounds (last)  -> Gemini: one short thank-you, no question
closing: "Thank you for sharing your thoughts. This concludes our conversation."
-> eyes close; the robot stays asleep, even if the participant steps back and returns,
   until the experimenter types `next <ID>`
```

While Gemini works the face is in "thinking"; after 3 s it says "Hmm...". If Gemini fails
or takes longer than 10 s, a fixed line is used ("Could you tell me a little more about
that?" or, after the last answer, "Thank you for sharing that."), so the interview never
stops. Furhat waits 2.5 s of pause before it decides an answer is over (lab demo: 1.8 s).

**Pace:** when the robot says two fixed lines in a row it pauses `PAUSE_BETWEEN_LINES_S`
(1 s) between them: introduction sentence 1 → 2, introduction → first question, Gemini's
thank-you or the skip line → next question, and before the closing line. A reply right
after an answer, the silence prompt and "Hmm..." have no extra pause.

**Errors:** an unexpected error in one round or one question is printed as
`[experiment] ERROR in ...` and logged as an `error` event; the interview goes on with the
next round (or the next question). It never shuts the program down.

**Skipping a question** ("That's completely fine. Let's move on." then the next question):

- a short answer (≤ 10 words) that is a skip request: "skip", "pass", "I'll pass", "next
  question", "I'd rather not say", "I prefer not to", "I don't want to answer"... ("I
  passed my exam" or "I skip breakfast" are answers; see `SKIP_PATTERNS`);
- Gemini sets `skip: true` (a longer way of saying they do not want to answer);
- silence: ~15 s → "Take your time. If you'd rather not answer, you can just say skip.",
  ~15 s more → skip (`SILENCE_S`; an empty listen lasts 5 s, so the real times are
  multiples of 5 s: 3 empty listens each). Silence only counts while the participant stands
  in the interaction zone and the robot is listening (not while it speaks or waits for
  Gemini); losing and finding the participant again restarts the count;
- the experimenter types `skip`.

**Concern:** if Gemini sets `concern: true` (serious distress, harming themselves or
others), the robot says one short caring sentence, asks nothing more and goes to the next
question. The terminal shows a red **CONCERN** banner with the answer, and an event is
logged. Check on the participant.

**Tracking drops / participant leaves mid-interview:** the robot's tracking sometimes
loses a person for a moment. After `person_left` it waits `LEAVE_GRACE_S` (15 s; lab demo
5 s): anyone back within that time is the same participant and the interview just goes on
(no sleep, no repeated introduction). After 15 s with nobody back the robot goes to sleep
(DORMANT). When someone comes back it says "Welcome back. Let's
continue." and asks the current question again from the start (no introduction). In the
golem condition coming back from the far zone goes through the summoning ritual again.

## Terminal commands

| command | what it does |
|---|---|
| `next P02` | close the current participant: new log session for P02, interview from the start, robot DORMANT. Someone still standing in front of the robot is ignored until they leave the camera view; P02 then walks up. |
| `skip` | skip the current question (immediately while the robot is listening, otherwise right after the current line) |
| `status` | participant, condition, robot state, question, round, finished or not |
| `help` | list the commands |

Ctrl+C stops the program. Typing `golem` / `normal` does nothing here, and saying "golem
mode" does not switch either.

## Checklist before the experiment

1. `python/.env` has `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) and `FURHAT_HOST`.
2. Offline checks (no robot needed):
   ```
   python -m interaction.replay --check
   python -m unittest discover -s experiment -p 'test_*.py' -t .
   python -m unittest discover -s interaction -p 'test_*.py' -t .
   python -m unittest discover -s vision -p 'test_*.py' -t .
   ```
3. LED on the real robot, both conditions, in the room's light:
   ```
   python -m experiment.led_preview --condition normal
   python -m experiment.led_preview --condition golem
   python -m experiment.led_preview --condition golem --color "#A040FF" --blue-scale 0.5
   ```
   It shows the sleep light, then the breathing light. When a combination looks right, copy
   it into `LED_COLOR` / `LED_BLUE_SCALE` in `script.py`. White and purple need more blue
   than the lab's gold (0.35); the defaults (0.6) are a first guess.
4. Distance: stand where participants will stand and check that the robot wakes at the
   intended spot (`python vision_debug.py --host <ip> --distance-unit m`, or watch the
   `[interaction]` lines).
5. Dry run each condition with yourself as `--participant TEST`, then look at the log
   (queries below) and delete or ignore the TEST sessions.
6. Volume and microphone: answer one question at a normal voice from the participant spot.

## Log (`--log-db`)

One `sessions` row per participant (`participant`, `condition`). Messages carry `question`
(`Q1`...) and `round` (0 = the question itself, 1..N = the answer number; robot lines
carry the number of answers given so far). `messages.source`: `intro`, `question`, `asr`
(participant), `reply` (Gemini or fallback), `skip`, `silence_prompt`, `filler`, `closing`,
`welcome_back`, `summon` (golem only). Events: `question` (Q id), `skip` (`Q1: keyword:
...`, `Q1: model`, `Q1: silence`, `Q1: experimenter`), `concern`, `fallback` (`Q2 round 1:
timeout after 10 s`, ...), `error` (`Q1 round 2: TypeError: ...`), `silence`, `session`,
`interview`. Visits, transitions and
perception are logged as in the lab demo (see `store/README.md`).

```sql
-- one participant's interview as a transcript
SELECT m.question, m.round, m.role, m.source, m.text
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE s.participant = 'P01' ORDER BY m.id;

-- participants per condition, and whether they finished
SELECT s.condition, s.participant,
       EXISTS(SELECT 1 FROM events e WHERE e.session_id = s.id AND e.type = 'interview') AS finished
  FROM sessions s WHERE s.participant IS NOT NULL ORDER BY s.condition, s.participant;

-- answer length (words) per condition and question
SELECT s.condition, m.question, COUNT(*) AS answers,
       ROUND(AVG(LENGTH(TRIM(m.text)) - LENGTH(REPLACE(TRIM(m.text), ' ', '')) + 1), 1) AS avg_words
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.role = 'user' GROUP BY s.condition, m.question ORDER BY m.question, s.condition;

-- total words spoken by each participant
SELECT s.condition, s.participant,
       SUM(LENGTH(TRIM(m.text)) - LENGTH(REPLACE(TRIM(m.text), ' ', '')) + 1) AS words
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.role = 'user' GROUP BY s.id ORDER BY s.condition;

-- skips by condition and reason
SELECT s.condition, SUBSTR(e.detail, 1, 2) AS question,
       TRIM(SUBSTR(e.detail, INSTR(e.detail, ':') + 1)) AS reason, COUNT(*)
  FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'skip' GROUP BY 1, 2, 3;

-- concerns (check these by hand)
SELECT s.participant, e.ts, e.detail FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'concern';

-- unexpected errors (the interview went on, check what was lost)
SELECT s.participant, e.ts, e.detail FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'error';

-- how often Gemini fell back, per condition
SELECT s.condition, COUNT(*) FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'fallback' GROUP BY s.condition;

-- robot response time (end of the answer -> robot starts its reply)
SELECT s.condition, COUNT(*), ROUND(AVG(m.latency_ms)), MAX(m.latency_ms)
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.source = 'reply' GROUP BY s.condition;

-- interview duration per participant (introduction -> closing line)
SELECT s.condition, s.participant,
       ROUND((julianday(MAX(m.ts)) - julianday(MIN(m.ts))) * 86400) AS seconds
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.source IN ('intro', 'closing') GROUP BY s.id;
```

The database holds what participants said: keep it out of git (`*.db` is ignored) and
handle it according to your consent form.

## Code

| file | |
|---|---|
| `script.py` | every text, the skip words, the Gemini prompt, LED colours, timings |
| `conditions.py` | the two conditions as `Scenario` + `InteractionConfig` |
| `interview.py` | `InterviewConversation(RealtimeConversation)`: the interview loop, skips, fallbacks, concern |
| `app.py` | wiring for `main.py --experiment` and the terminal commands |
| `led_preview.py` | LED preview on the robot |
| `test_experiment.py` | offline tests (scripted participant, fake Gemini) |

The lab code is reused through configuration: `InteractionConfig(summon=False,
summon_lines=..., opening_cue=None, rewake_after_rest=False, dormant_led=...)` and the controller's
`can_wake` callback (`not conversation.finished`). Their defaults keep the lab demo as it was.
