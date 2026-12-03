"""InterviewConversation: the fixed-question interview of the experiment.

Flow per participant (one controller session = from AWAKE until the robot sleeps):

    introduction (INTRO lines)              -- once per participant
    for each question:
        question (fixed line)
        answer k < rounds -> Gemini words one follow-up in the fixed direction followups[k-1]
                             (short response to the answer + one open question)
        answer rounds     -> no Gemini call; TRANSITION_LINE ("Okay.") and the next question
    closing line -> session ends -> on_rest("interview finished") -> controller RESTING

A question is skipped ("That's completely fine. Let's move on.") when:
    the answer is short and is a skip request (is_skip_request), Gemini sets "skip",
    the participant stays silent (~15 s prompt, ~15 s more), or the experimenter types `skip`.
Gemini's "concern" flag: one caring line, alert the experimenter, next question.

A short "sorry?" / "can you repeat that?" (is_repeat_request) or the experimenter's `repeat`
makes the robot say "Of course." and the last question again (the main question or the
follow-up, word for word). It is not an answer; at most MAX_REPEATS per answer.

Two fixed lines in a row (introduction, the transition or skip line before the next
question) are separated by PAUSE_BETWEEN_LINES_S. An unexpected error in one round or
one question is printed and logged as an "error" event; the interview goes on with the
next round or question, so run() never stops the program.

The participant left mid-interview and the robot went DORMANT: the next session says
"Welcome back. Let's continue." and asks the current question again from its start.

Gemini sees the history of what was actually said (questions, answers, replies) plus one
turn instruction that is never stored. Every text lives in experiment/script.py.
"""
import asyncio
import re
import time
import traceback
from dataclasses import dataclass

from google.genai import types

from conversation.realtime_conversation import REPAIR_LINE, RealtimeConversation
from gui.expressions import perform
from scenario.scenario_module import _json_object, parse_model_reply

from . import script


def validate_questions(questions, rounds: int):
    """Every question needs an id, a text and exactly rounds - 1 follow-up directions."""
    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    seen = set()
    for number, question in enumerate(questions, 1):
        qid = question.get("id") or f"question {number}"
        if not question.get("id") or not question.get("text") or "followups" not in question:
            raise ValueError(f"{qid} in experiment/script.py QUESTIONS needs id, text and followups")
        if not isinstance(question["followups"], (tuple, list)):
            raise ValueError(f"{qid}: followups must be a tuple of strings, e.g. (\"how they felt\",)")
        if qid in seen:
            raise ValueError(f"{qid} appears twice in experiment/script.py QUESTIONS")
        seen.add(qid)
        count = len(question["followups"])
        if count != rounds - 1:
            raise ValueError(
                f"{qid} has {count} followups, but rounds = {rounds} needs {rounds - 1} "
                f"(one per answer except the last). Fix QUESTIONS in experiment/script.py or --rounds.")


# ---- utterance classification ----

def _normalize(text: str) -> list[str]:
    text = (text or "").lower().replace("’", "'")
    return re.sub(r"[^a-z'\s]", " ", text).split()


def _matches(text: str, max_words: int, patterns) -> bool:
    words = _normalize(text)
    if not words or len(words) > max_words:
        return False
    while words and words[0] in script.SKIP_LEADING_WORDS:
        words.pop(0)
    phrase = " ".join(words)
    return bool(phrase) and any(re.search(p, phrase) for p in patterns)


def is_skip_request(text: str) -> bool:
    """A short answer (<= SKIP_MAX_WORDS words) that asks to skip the question."""
    return _matches(text, script.SKIP_MAX_WORDS, script.SKIP_PATTERNS)


def is_repeat_request(text: str) -> bool:
    """A short utterance (<= REPEAT_MAX_WORDS words) asking to hear the question again."""
    return _matches(text, script.REPEAT_MAX_WORDS, script.REPEAT_PATTERNS)


def is_noise(text: str) -> bool:
    """Only filler sounds ("um", "uh"): not an answer."""
    words = _normalize(text)
    return bool(words) and all(w in script.NOISE_WORDS for w in words)


@dataclass(frozen=True)
class InterviewReply:
    say: str
    emotion: str = "neutral"
    skip: bool = False
    concern: bool = False
    raw: str | None = None
    fallback: bool = False   # a fixed line, not written by Gemini


def _flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value is True


def parse_interview_reply(raw: str) -> InterviewReply:
    """{"say", "emotion", "skip", "concern"} -> InterviewReply. Missing flags are False."""
    base = parse_model_reply(raw)
    data = _json_object((raw or "").strip()) or {}
    return InterviewReply(base.say, base.emotion, _flag(data.get("skip")), _flag(data.get("concern")), raw)


@dataclass(frozen=True)
class Skipped:
    reason: str   # "silence" | "experimenter"


@dataclass(frozen=True)
class RepeatRequest:
    by: str   # "experimenter" (terminal `repeat`)


def _merge_roles(contents: list[types.Content]) -> list[types.Content]:
    """Join neighbouring contents of the same role (question after reply, etc.) into one."""
    merged: list[types.Content] = []
    for content in contents:
        if merged and merged[-1].role == content.role:
            merged[-1] = types.Content(role=content.role,
                                       parts=list(merged[-1].parts) + list(content.parts))
        else:
            merged.append(content)
    return merged


def default_alert(text: str):
    """Make a concern impossible to miss in the experimenter's terminal."""
    bar = "!" * 72
    print(f"\a\n\033[1;41;97m{bar}\n  CONCERN  {text}\n{bar}\033[0m\n", flush=True)


class InterviewConversation(RealtimeConversation):
    def __init__(self, furhat, scenario, *, condition: str, participant: str,
                 rounds: int = script.ROUNDS, questions=script.QUESTIONS, alert=default_alert, **kwargs):
        validate_questions(questions, rounds)   # fail at start-up, not in front of a participant
        kwargs.setdefault("wait_for_session", True)
        super().__init__(furhat, scenario, **kwargs)
        self.condition = condition
        self.participant = participant
        self.rounds = rounds
        self.questions = tuple(questions)
        self.alert = alert
        self.filler_line = script.FILLER_LINE
        self.filler_delay_s = script.FILLER_DELAY_S
        self.end_speech_timeout = script.END_SPEECH_TIMEOUT_S
        self.reply_timeout_s = script.REPLY_TIMEOUT_S
        self.silence_s = script.SILENCE_S
        self.pause_s = script.PAUSE_BETWEEN_LINES_S
        self.transition_line = script.TRANSITION_LINE
        self._just_spoke = False   # the robot's last action was speaking (no listen since)
        self._skip_requested = False
        self._repeat_requested = False
        self._ctx: dict = {}   # question / round written with every message
        self._reset_interview()

    def _reset_interview(self):
        self.q_index = 0
        self.round = 0
        self.intro_done = False
        self.finished = False
        self.history = []
        self._ctx = {}

    # ---- controls (controller, terminal) ----

    def listen_phrases(self) -> list[str]:
        return list(script.LISTEN_PHRASES)   # no "golem mode" / "normal mode" switching

    def start_session(self, opening_cue=None, fallback_line: str = "", resume: bool = False,
                      keep_history: bool = False):
        """Controller hook (AWAKE). The opening arguments are ignored: the interview knows
        whether this is the introduction or a "welcome back"."""
        self._session_id += 1
        self._session_active = True
        self._silent_since = None
        self._silence_stage = 0
        self._skip_requested = False
        self._repeat_requested = False
        self._just_spoke = False
        if self.gui:
            self.gui.idle.mode = "listening"
        self._session_wake.set()

    async def new_participant(self, participant: str):
        """Terminal `next <ID>`: stop talking, start the interview over, new log session."""
        await self.end_session()
        self.participant = participant
        self._reset_interview()
        self._skip_requested = False
        self._repeat_requested = False
        if self.log:
            await self.log.end_session()
            await self.log.start_session(self.model, self.scenario.scenario.name,
                                         self.scenario.instruction_text(),
                                         participant=participant, condition=self.condition)

    def request_skip(self) -> bool:
        """Terminal `skip`: skip the current question (now if listening, else after the current line)."""
        if not self._session_active or self.finished or not self.intro_done:
            return False
        self._skip_requested = True
        future = self._listen_future
        if future and not future.done():
            future.set_result("")
            asyncio.get_running_loop().create_task(self._quiet_listen_stop())
        return True

    def request_repeat(self) -> bool:
        """Terminal `repeat`: say the last question again (now if listening, else at the next listen)."""
        if not self._session_active or self.finished or not self.intro_done:
            return False
        self._repeat_requested = True
        future = self._listen_future
        if future and not future.done():
            future.set_result("")
            asyncio.get_running_loop().create_task(self._quiet_listen_stop())
        return True

    async def _quiet_listen_stop(self):
        try:
            await self.furhat.request_listen_stop()
        except Exception:
            pass

    @property
    def question_id(self) -> str | None:
        if self.q_index < len(self.questions):
            return self.questions[self.q_index]["id"]
        return None

    def status(self) -> dict:
        return dict(participant=self.participant, condition=self.condition,
                    question=self.question_id or "-", question_number=f"{min(self.q_index + 1, len(self.questions))}/{len(self.questions)}",
                    round=f"{self.round}/{self.rounds}", intro_done=self.intro_done,
                    finished=self.finished, talking=self._session_active)

    # ---- main loop ----

    async def run(self):
        if self.log:
            await self.log.start_session(self.model, self.scenario.scenario.name,
                                         self.scenario.instruction_text(),
                                         participant=self.participant, condition=self.condition)
        try:
            try:
                await self.furhat.request_listen_config(languages=["en-US"], phrases=self.listen_phrases())
            except Exception as e:
                await self._report_error("listen config", e)
            while not self.stop_event.is_set():
                if not self._session_active:
                    await self._set_state("idle")
                    self._session_wake.clear()
                    await self._wait_for_session_change()
                    continue
                session_id = self._session_id
                try:
                    await self._interview(session_id)
                except Exception as e:   # last resort; rounds and questions catch their own errors
                    await self._report_error("interview", e)
                if self._in_session(session_id) and not self.stop_event.is_set():
                    await self.end_session()   # never spin on a session that has nothing left to do
        finally:
            await self._set_state("stopped")
            if self.log:
                await self.log.end_session()

    def _alive(self, session_id: int) -> bool:
        return self._in_session(session_id) and not self.stop_event.is_set()

    async def _report_error(self, where: str, error: Exception):
        """Print and log an unexpected error; the caller carries on with the interview."""
        detail = f"{where}: {type(error).__name__}: {error}"
        print(f"[experiment] ERROR in {detail} (the interview continues)", flush=True)
        traceback.print_exception(error)
        try:
            await self._log_event("error", detail)
        except Exception:
            pass

    async def _say_safely(self, text: str, source: str, where: str):
        try:
            await self._say(text, source)
        except Exception as e:
            await self._report_error(where, e)

    async def _interview(self, session_id: int):
        if self.finished:
            return
        if not self.intro_done:
            self._ctx = {}
            await self._log_event("session", f"start {self.participant} ({self.condition})")
            for number, line in enumerate(script.INTRO[self.condition], 1):
                await self._say_safely(line, "intro", f"introduction line {number}")
                if not self._alive(session_id):
                    return
            self.intro_done = True
        else:
            self._ctx = {}
            await self._log_event("session", "welcome back")
            await self._say_safely(script.WELCOME_BACK, "welcome_back", "welcome back")
            if not self._alive(session_id):
                return
        while self.q_index < len(self.questions):
            outcome = None
            try:
                outcome = await self._ask_question(session_id)
            except Exception as e:   # this question is lost; go on with the next one
                await self._report_error(self.questions[self.q_index]["id"], e)
            if not self._alive(session_id):
                return   # left mid-question: it starts again from the question next time
            self.q_index += 1
            if outcome == "answered" and self.transition_line and self.q_index < len(self.questions):
                self._ctx = {}
                await self._say_safely(self.transition_line, "transition", "transition")
                if not self._alive(session_id):
                    return
        self._ctx = {}
        await self._say_safely(script.CLOSING, "closing", "closing")
        if not self._alive(session_id):
            return
        self.finished = True
        self.round = 0
        await self._log_event("interview", "finished")
        print(f"[experiment] {self.participant}: interview finished. Type `next <ID>` for the next participant.")
        await self.end_session()
        if self.on_rest:
            try:
                self.on_rest("interview finished")
            except Exception as e:
                await self._report_error("rest after closing", e)

    async def _ask_question(self, session_id: int) -> str | None:
        """Ask the current question. Returns how it ended: "answered" (all rounds), "skipped",
        "concern", or None when the session ended in the middle."""
        entry = self.questions[self.q_index]
        qid, question, followups = entry["id"], entry["text"], tuple(entry["followups"])
        self.round = 0
        self._ctx = {"question": qid, "round": 0}
        self._skip_requested = False
        self._repeat_requested = False
        await self._log_event("question", qid)
        await self._say(question, "question")
        last_asked = question   # what a repeat request repeats: the question or the latest follow-up
        answers = repeats = 0
        while answers < self.rounds:
            if not self._alive(session_id):
                return None
            heard = await self._listen_turn(session_id, qid)
            if heard is None:
                return None
            if isinstance(heard, Skipped):
                await self._skip(qid, heard.reason)
                return "skipped"
            if isinstance(heard, RepeatRequest) or is_repeat_request(heard):
                repeats += 1
                request = "" if isinstance(heard, RepeatRequest) else heard
                by = heard.by if isinstance(heard, RepeatRequest) else "participant"
                await self._repeat(qid, answers + 1, last_asked, repeats, by, request)
                continue   # not an answer: listen again for the same round
            answers += 1
            repeats = 0
            self.round = answers
            self._ctx = {"question": qid, "round": answers}
            print(f"User ({qid} {answers}/{self.rounds}): {heard}")
            await self._log_message("user", heard, source="asr")
            if is_skip_request(heard):
                self._remember("user", heard)
                await self._skip(qid, f"keyword: {heard}")
                return "skipped"
            if answers >= self.rounds:
                self._remember("user", heard)   # last answer: no follow-up, no Gemini call
                return "answered"
            direction = followups[answers - 1]
            if self.gui:
                await self.gui.idle.on_waiting_for_model()
            try:
                reply = await self._model_turn(qid, question, heard, answers, direction, session_id)
                if not self._alive(session_id):
                    return None
                self._remember("user", heard)
                if self._skip_requested:
                    await self._skip(qid, "experimenter")
                    return "skipped"
                if reply.concern:
                    await self._concern(qid, heard, reply)
                    return "concern"
                if reply.skip:
                    await self._skip(qid, "model")
                    return "skipped"
                await self._show_emotion(reply)
                if not reply.fallback:
                    await self._log_event("followup", f"{qid} followup {answers}: {direction}")
                await self._say(reply.say, "reply")
                last_asked = reply.say
            except Exception as e:   # this round is lost; go on with the next answer
                await self._report_error(f"{qid} round {answers}", e)
            finally:
                if self.gui:
                    await self.gui.idle.on_reply_done()
        return "answered"   # not reached: the last answer returns above

    async def _listen_turn(self, session_id: int, qid: str):
        """One answer: the text, Skipped(...), RepeatRequest(...), or None when the session ended."""
        self._silent_since = None
        self._silence_stage = 0
        while True:
            if not self._alive(session_id):
                return None
            if self._skip_requested:
                return Skipped("experimenter")
            if self._repeat_requested:
                self._repeat_requested = False
                return RepeatRequest("experimenter")
            if self._silent_since is None:
                self._silent_since = self.clock()
            self._just_spoke = False
            heard = (await self._listen_once()).strip()
            if not self._alive(session_id):
                return None
            if self._skip_requested:
                return Skipped("experimenter")
            if self._repeat_requested:
                self._repeat_requested = False
                return RepeatRequest("experimenter")
            if heard and not is_noise(heard):
                self._heard_at = time.monotonic()   # response-time measurement
                self._silent_since = None
                if self.gui:
                    await self.gui.idle.on_user_turn_start()
                return heard
            if heard or not self._visitor_close:
                self._silent_since = None   # a sound, or nobody in front of the robot: not silence
                continue
            if self._silent_since is None:
                # Reset during the listen (set_visitor_close(True) after the tracking was lost
                # and found again): count the silence from now.
                self._silent_since = self.clock()
                continue
            if self.clock() - self._silent_since < self.silence_s:
                continue
            if self._silence_stage == 0:
                self._silence_stage = 1
                await self._log_event("silence", f"{qid}: prompt")
                await self._say(script.SILENCE_PROMPT, "silence_prompt")   # restarts the silence count
            else:
                return Skipped("silence")

    async def _model_turn(self, qid: str, question: str, answer: str, round_: int, direction: str,
                          session_id: int) -> InterviewReply:
        """Gemini words one follow-up in the given direction (or sets skip / concern)."""
        instruction = script.TURN_FOLLOWUP.format(question=question, answer=answer, direction=direction)
        contents = _merge_roles(self.history + [types.Content(role="user", parts=[types.Part(text=instruction)])])
        self._filler_started = False
        filler = asyncio.create_task(self._filler_after_delay(session_id))
        raw, problem = "", None
        try:
            raw = await asyncio.wait_for(self._generate(contents, remember=False), timeout=self.reply_timeout_s)
        except asyncio.TimeoutError:
            problem = f"timeout after {self.reply_timeout_s:.0f} s"
        except Exception as e:   # the interview must never stop on a model problem
            problem = f"error: {e}"
        finally:
            if self._filler_started:
                await asyncio.wait({filler})
            else:
                filler.cancel()
                await asyncio.gather(filler, return_exceptions=True)
        reply = parse_interview_reply(raw) if raw and raw != REPAIR_LINE else None
        if reply is not None and (reply.say or reply.skip):
            return reply
        if problem is None:
            problem = "no reply" if not raw or raw == REPAIR_LINE else "unusable reply"
        print(f"[experiment] Gemini {problem}: using fallback line")
        await self._log_event("fallback", f"{qid} round {round_}: {problem}")
        return InterviewReply(script.FALLBACK_FOLLOWUP, "neutral", raw=raw or None, fallback=True)

    async def _show_emotion(self, reply: InterviewReply):
        self._pending_reply = {"emotion": reply.emotion, "raw_text": reply.raw}   # logged by _speak()
        if self.gui and self.gui.golem.awake and not self.stop_event.is_set():
            try:
                await perform(self.gui.face, reply.emotion)
            except Exception as e:
                print(f"[experiment] expression failed: {e}")

    async def _repeat(self, qid: str, turn: int, last_asked: str, count: int, by: str, request: str):
        """Say "Of course." and the last question again; past MAX_REPEATS only the skip hint."""
        if request:
            print(f"User ({qid}, asks to repeat): {request}")
            await self._log_message("user", request, source="repeat_request")
            self._remember("user", request)
        if count > script.MAX_REPEATS:
            await self._log_event("repeat", f"{qid} round {turn}: limit reached ({by})")
            await self._say(script.REPEAT_LIMIT_LINE, "repeat_limit")
            return
        print(f"[experiment] repeat {qid} round {turn} ({count}/{script.MAX_REPEATS}, {by})")
        await self._log_event("repeat", f"{qid} round {turn}: {count}/{script.MAX_REPEATS} ({by})")
        if script.REPEAT_PREFIX:
            await self._say(script.REPEAT_PREFIX, "repeat")
        await self._say(last_asked, "repeat")   # PAUSE_BETWEEN_LINES_S after the prefix

    async def _skip(self, qid: str, reason: str):
        self._skip_requested = False
        print(f"[experiment] skip {qid} ({reason})")
        await self._log_event("skip", f"{qid}: {reason}")
        await self._say(script.SKIP_LINE, "skip")

    async def _concern(self, qid: str, answer: str, reply: InterviewReply):
        self.alert(f"participant {self.participant}, {qid} answer {self.round}: \"{answer}\"  "
                   f"-> the robot moves on to the next question; check on the participant.")
        await self._log_event("concern", f"{qid} round {self.round}: {answer}")
        reply = InterviewReply(reply.say or script.CONCERN_FALLBACK, reply.emotion, raw=reply.raw)
        await self._show_emotion(reply)
        await self._say(reply.say, "reply")

    # ---- speaking, history, log ----

    async def _say(self, text: str, source: str):
        """Speak a line and keep it in the history (only what is actually said goes there).

        Directly after another line (no listening in between) wait pause_s first.
        """
        if self._just_spoke and self.pause_s > 0:
            await asyncio.sleep(self.pause_s)
            if not self._session_active or self.stop_event.is_set():
                return   # the session ended during the pause: say nothing
        await self._speak(text, source=source)
        self._remember("model", text)
        self._just_spoke = True

    def _remember(self, role: str, text: str):
        self.history.append(types.Content(role=role, parts=[types.Part(text=text)]))
        self._trim_history()

    def _trim_history(self):
        if len(self.history) > 40:
            self.history = self.history[-40:]

    async def _log_message(self, role: str, text: str, interrupted: bool = False, **extra):
        for key, value in self._ctx.items():
            extra.setdefault(key, value)
        await super()._log_message(role, text, interrupted, **extra)
