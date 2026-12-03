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
`--no-vision` are refused in this mode. `--log-db` and `--participant` are required (the
console does not ask for the ID, unlike the lab demo). Keep **one** `--log-db` file for the
whole study. If the ID already has a session in that file, a WARNING is printed at start-up
(and on `next <ID>`); nothing waits for a confirmation, so read it and restart (or type
`next <ID>` with the right ID) if it was a typo.

All texts (introduction, questions, closing, prompts, skip words, Gemini prompt, LED
colours) are in [`script.py`](script.py). Edit that file only.

## What differs between the conditions

Exactly three things (checked by `test_experiment.py`):

| | normal | golem |
|---|---|---|
| Introduction (one sentence) | "Let's talk about your recent life and feelings." | "Tell me anything about your recent life and feelings." |
| Waking up | no summoning: the far zone does nothing; walking into the interaction zone wakes the robot | summoning ritual: far zone ≥ 1.5 s → SUMMONING (half-open eyes, up to two summon lines, below) → interaction zone → awake |
| LED | white breathing light, dim white while asleep | purple breathing light, dim purple while asleep |

**Summon lines (golem only).** "Traveller... come closer." when the participant has stood
1.5 s in the far zone, then "Step nearer... and be heard." 10 s later if they are still in
the far zone. They avoid the first person and the word "Golem". Change them in
`SUMMON_LINES` in `script.py` (the lab demo keeps its own lines in `interaction/controller.py`).

Everything else is the same: the robot's startup voice (not the golem male voice), the
startup face, the expressions, the Gemini system prompt,
questions, follow-up rules, closing, filler ("Hmm...") and fallbacks. There is no
clothing comment. The camera stream is not started (the distance comes from Furhat's user
tracking) and no image is sent to Gemini.

## Interview flow

```
wake up -> introduction (1 fixed sentence, INTRO in script.py)
for each question in script.QUESTIONS:
    the robot reads the question
    answer 1  -> follow-up in direction followups[0]   (Gemini words it)
    answer 2  -> follow-up in direction followups[1]   (Gemini words it)
    answer 3  -> no Gemini call, no thank-you: "Okay." (TRANSITION_LINE), then the next question
after the last answer of the last question: straight to the closing
closing: "Thank you for sharing your thoughts. This concludes our conversation."
-> eyes close; the robot stays asleep, even if the participant steps back and returns,
   until the experimenter types `next <ID>`
```

(With `--rounds N`: answers 1..N-1 get follow-ups, answer N does not. Every question must
have exactly N-1 follow-up directions; otherwise the program refuses to start and names the
question.)

**Follow-up directions** are fixed per question in `QUESTIONS` in `script.py`; Gemini only
words them naturally:

| question | after answer 1, ask about | after answer 2, ask about |
|---|---|---|
| Q1 "How have the last few days been for you? Anything fun?" | one moment from those days that stood out to them, and what happened | how that moment made them feel |
| Q2 "What do you usually do in your spare time? Why?" | how doing it makes them feel | how they got into it, or what they enjoy most about it |
| Q3 "Is there something you've been feeling worried or uncertain about recently? If you feel comfortable sharing, how has it affected you?" | how they feel when they think about it | what helps them, or what they hope for, about it |

Each turn Gemini gets the question, this answer and this turn's direction (`TURN_FOLLOWUP`)
and must say one very short, natural response to what was said (no judgement, no "thank
you") plus one open question in that direction, at most 25 words in all. The follow-up may
not be more private or emotional than the participant's own words and does not dig into
things mentioned in passing. If the participant has nothing to say ("No, not really"),
Gemini sets `skip: true` and the robot moves on. The only thank-you is the closing line.

`TRANSITION_LINE = ""` removes "Okay." (straight to the next question). There is no
transition line after a skip or a concern line, and none before the closing.

While Gemini works the face is in "thinking"; after 3 s it says "Hmm...". If Gemini fails
or takes longer than 10 s, the fixed follow-up "Could you tell me a little more about
that?" is used, so the interview never stops. Furhat waits 5 s of pause before it decides
an answer is over (lab demo: 1.8 s).

**Pace:** when the robot says two fixed lines in a row it pauses `PAUSE_BETWEEN_LINES_S`
(1 s) between them: introduction → first question (and between introduction lines if
`INTRO` has more than one), "Okay."
or the skip line → next question. A follow-up right after an answer, "Okay.", the closing
after the last answer, the silence prompt and "Hmm..." have no extra pause.

**Errors:** an unexpected error in one round or one question is printed as
`[experiment] ERROR in ...` and logged as an `error` event; the interview goes on with the
next round (or the next question). It never shuts the program down.

**Repeating a question:** if the participant did not catch the question, the robot says
"Of course.", pauses 1 s and says the last thing it asked again: the main question, or the
follow-up word for word (no new Gemini call). Triggers:

- a short utterance (≤ 8 words) asking for it: "repeat (please)", "sorry?", "pardon?",
  "what?", "excuse me?", "come again?", "can you repeat that?", "could you say that again?",
  "I didn't catch / hear / understand that", "what was the question?" (`REPEAT_PATTERNS`;
  "I had to repeat the exam" or "Sorry, I was busy" are answers). A bare "sorry" counts:
  the recognizer drops the question mark;
- the experimenter types `repeat`.

A repeat request is not an answer (the round stays the same, the silence count restarts).
At most `MAX_REPEATS` (2) per answer; a third request gets "No problem. If you'd rather not
answer, you can just say skip." instead. The lead-in, the limit and the limit line are in
`script.py` (`REPEAT_PREFIX = ""` repeats without "Of course.").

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
logged. Check on the participant. The last answer of each question is not sent to Gemini,
so it is never checked for concern: the experimenter has to listen to it.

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
| `next P02` | close the current participant: the log session ends, a new one starts with `participant_id` P02 (WARNING if P02 is already in the file), interview from the start, robot DORMANT. Someone still standing in front of the robot is ignored until they leave the camera view; P02 then walks up. |
| `skip` | skip the current question (immediately while the robot is listening, otherwise right after the current line) |
| `repeat` | "Of course." and the last question or follow-up again (immediately while listening, otherwise at the next listen) |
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

One `sessions` row per participant (`participant_id`, `condition`); `next <ID>` closes the
current session and opens one for the next ID in the same run. Messages and events carry `t`
(seconds since that session started). Messages carry `question`
(`Q1`...) and `round` (0 = the question itself, 1..N = the answer number; robot lines
carry the number of answers given so far). `messages.source`: `intro`, `question`, `asr`
(participant), `reply` (Gemini's follow-up or the fallback), `transition` ("Okay."), `skip`,
`silence_prompt`, `filler`, `closing`, `welcome_back`, `summon` (golem only),
`repeat_request` (participant asking to repeat; not an answer, so not `asr`), `repeat`
("Of course." and the repeated question), `repeat_limit`. Events: `repeat` (`Q2 round 1:
1/2 (participant)`, `... limit reached ...`),
`question` (Q id), `followup` (`Q1 followup 1: how they felt during it`, for every follow-up
Gemini wrote), `skip` (`Q1: keyword: ...`, `Q1: model`, `Q1: silence`, `Q1: experimenter`),
`concern`, `fallback` (`Q2 round 1: timeout after 10 s`, ...), `error` (`Q1 round 2:
TypeError: ...`), `silence`, `session`, `interview`. As in the lab demo, distance,
tracking and state transitions are not stored (see `store/README.md`).

```sql
-- one participant's interview as a transcript
SELECT m.t, m.question, m.round, m.role, m.source, m.text
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE s.participant_id = 'P01' ORDER BY m.id;

-- participants per condition, and whether they finished
SELECT s.condition, s.participant_id,
       EXISTS(SELECT 1 FROM events e WHERE e.session_id = s.id AND e.type = 'interview') AS finished
  FROM sessions s WHERE s.participant_id IS NOT NULL ORDER BY s.condition, s.participant_id;

-- answer length (words) per condition and question
SELECT s.condition, m.question, COUNT(*) AS answers,
       ROUND(AVG(LENGTH(TRIM(m.text)) - LENGTH(REPLACE(TRIM(m.text), ' ', '')) + 1), 1) AS avg_words
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.role = 'user' AND m.source = 'asr' GROUP BY s.condition, m.question ORDER BY m.question, s.condition;

-- total words spoken by each participant
SELECT s.condition, s.participant_id,
       SUM(LENGTH(TRIM(m.text)) - LENGTH(REPLACE(TRIM(m.text), ' ', '')) + 1) AS words
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.role = 'user' AND m.source = 'asr' GROUP BY s.id ORDER BY s.condition;

-- repeat requests per participant (did one condition need more repeats?)
SELECT s.condition, s.participant_id, COUNT(*) AS repeats
  FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'repeat' GROUP BY s.id ORDER BY s.condition;

-- skips by condition and reason
SELECT s.condition, SUBSTR(e.detail, 1, 2) AS question,
       TRIM(SUBSTR(e.detail, INSTR(e.detail, ':') + 1)) AS reason, COUNT(*)
  FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'skip' GROUP BY 1, 2, 3;

-- concerns (check these by hand)
SELECT s.participant_id, e.ts, e.detail FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'concern';

-- unexpected errors (the interview went on, check what was lost)
SELECT s.participant_id, e.ts, e.detail FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'error';

-- each follow-up next to the direction it was meant to follow (check by hand)
SELECT s.participant_id, m.question, m.round, e.detail AS direction, m.text AS follow_up
  FROM messages m JOIN sessions s ON s.id = m.session_id
  JOIN events e ON e.session_id = m.session_id AND e.type = 'followup'
   AND e.detail LIKE m.question || ' followup ' || m.round || ':%'
 WHERE m.source = 'reply' ORDER BY m.id;

-- how often Gemini fell back, per condition
SELECT s.condition, COUNT(*) FROM events e JOIN sessions s ON s.id = e.session_id
 WHERE e.type = 'fallback' GROUP BY s.condition;

-- robot response time (end of the answer -> robot starts its reply)
SELECT s.condition, COUNT(*), ROUND(AVG(m.latency_ms)), MAX(m.latency_ms)
  FROM messages m JOIN sessions s ON s.id = m.session_id
 WHERE m.source = 'reply' GROUP BY s.condition;

-- interview duration per participant (introduction -> closing line)
SELECT s.condition, s.participant_id, ROUND(MAX(m.t) - MIN(m.t)) AS seconds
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
