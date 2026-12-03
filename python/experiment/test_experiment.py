"""Offline tests for the experiment mode. From python/:

    python -m unittest discover -s experiment -p 'test_*.py' -t .

Real code: InterviewConversation, InteractionController, ExperimentScenarioManager,
GolemGUI, ConversationLog. Fake: the robot (ScriptedFurhat: each listen returns the
next scripted answer and moves a fake clock) and Gemini (fake _generate).
"""
import asyncio
import dataclasses
import math
import os
import sqlite3
import tempfile
import unittest

from gui import GolemGUI
from interaction.controller import AWAKE, DORMANT, RESTING, SUMMONING, SUMMON_LINES, InteractionConfig, \
    InteractionController
from interaction.test_interaction import ScriptedFurhat
from store import ConversationLog

from experiment import script
from experiment.app import Experiment
from experiment.conditions import ExperimentScenarioManager, interaction_config, make_scenario
from experiment.interview import InterviewConversation, is_repeat_request, is_skip_request, validate_questions

SILENCE = ("", script.NO_SPEECH_TIMEOUT_S)
# empty listens until the silence prompt (and again until the skip): SILENCE_S rounded up to 5 s
SILENT_LISTENS = math.ceil(script.SILENCE_S / script.NO_SPEECH_TIMEOUT_S)
FOLLOW = "That sounds like it mattered to you. What made it stand out?"
Q1, Q2, Q3 = (q["text"] for q in script.QUESTIONS)
FOLLOWUPS = {q["id"]: q["followups"] for q in script.QUESTIONS}
OKAY = script.TRANSITION_LINE
INTRO_N = script.INTRO["normal"]
INTRO_G = script.INTRO["golem"]


def reply(say, emotion="warm", skip=False, concern=False):
    import json
    return json.dumps({"say": say, "emotion": emotion, "skip": skip, "concern": concern})


def answers(n, text="I went hiking with my friends last weekend."):
    return [(f"{text} ({i + 1})", 2.0) for i in range(n)]


def questions(*followup_counts):
    """The real question texts with made-up follow-up directions: questions(1, 1) -> 2 questions
    with one follow-up each (for rounds=2)."""
    texts = (Q1, Q2, Q3)
    return tuple(dict(id=f"Q{i + 1}", text=texts[i],
                      followups=tuple(f"direction {i + 1}.{k + 1}" for k in range(n)))
                 for i, n in enumerate(followup_counts))


class CapturingFurhat(ScriptedFurhat):
    async def request_listen_start(self, **kw):
        self.listen_kwargs = kw
        await super().request_listen_start(**kw)

    async def request_listen_config(self, **kw):
        self.listen_config = kw
        await super().request_listen_config(**kw)


class ExperimentRig(unittest.IsolatedAsyncioTestCase):
    """Builds the experiment for one condition with a scripted participant."""

    condition = "normal"

    async def build(self, listens, condition=None, rounds=3, questions=script.QUESTIONS, db=None):
        condition = condition or self.condition
        self.furhat = CapturingFurhat(listens)
        self.scenario = ExperimentScenarioManager(condition)
        self.scenario.bind(self.furhat)
        self.scenario.builtin_blinking = False
        await self.scenario.apply()
        self.gui = GolemGUI(self.furhat)
        self.gui.face.led_allowed = lambda: not self.scenario.owns_led()
        self.furhat.gui = self.gui
        await self.gui.golem.sleep()
        self.log = ConversationLog(db) if db else None
        self.alerts = []
        self.conv = InterviewConversation(self.furhat, self.scenario, condition=condition, participant="P01",
                                          rounds=rounds, questions=questions, api_key="offline-test",
                                          gui=self.gui, log=self.log, alert=self.alerts.append)
        self.conv.clock = lambda: self.furhat.now
        self.conv.filler_delay_s = 5.0   # no filler unless a test wants one
        self.conv.pause_s = 0.0          # no pauses between lines unless a test wants them
        self.logged_events = []
        original_log_event = self.conv._log_event

        async def capture(type_, detail=""):
            self.logged_events.append((type_, detail))
            await original_log_event(type_, detail)
        self.conv._log_event = capture
        self.prompts = []
        self.model = []   # queued raw replies / exceptions / ("slow", seconds); empty -> FOLLOW

        async def fake_generate(contents, remember, use_json=True):
            self.prompts.append(contents)
            if self.model:
                item = self.model.pop(0)
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, tuple):
                    await asyncio.sleep(item[1])
                    return reply(FOLLOW)
                return item
            return reply(FOLLOW)

        self.conv._generate = fake_generate
        self.controller = InteractionController(
            self.furhat, self.gui, self.conv, self.scenario, config=interaction_config(condition),
            clock=lambda: self.furhat.now, log=lambda *_: None, store=self.log,
            can_wake=lambda: not self.conv.finished)
        self.experiment = Experiment(self.conv, self.controller)
        self.seq = 0
        await self.controller.start()
        self.task = asyncio.create_task(self.conv.run())
        await asyncio.sleep(0.05)

    async def asyncTearDown(self):
        if not hasattr(self, "conv"):
            return
        await self.conv.stop()
        await self.controller.stop()
        await asyncio.wait({self.task}, timeout=2)
        await self.scenario.aclose()
        if self.log:
            self.log.close()

    async def state(self, zone, event=None, user="u1", settle=0.05):
        events = []
        if event:
            self.seq += 1
            events.append({"name": event, "sequence": self.seq, "user_id": user})
        visible = zone in ("far", "interaction")
        await self.controller.on_state(dict(status="ok", zone=zone, target_visible=visible, events=events))
        await asyncio.sleep(settle)

    async def until(self, condition, timeout=3.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not condition():
            if loop.time() > end:
                self.fail(f"timed out; spoken so far: {self.spoken()}")
            await asyncio.sleep(0.02)

    async def walk_in(self):
        await self.state("interaction", "person_entered")
        # a short fake interview can be over (RESTING) before the first poll
        await self.until(lambda: any(b == AWAKE for _, _, b, _ in self.controller.transitions))

    def spoken(self):
        return [kw["text"] for _, call, kw in self.furhat.calls if call == "speak"]

    def events(self, kind):
        return [d for t, d in self.logged_events if t == kind]


class InterviewFlowTests(ExperimentRig):
    async def test_full_run_speaking_order(self):
        await self.build(answers(9))
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        expected = [*INTRO_N, Q1, FOLLOW, FOLLOW, OKAY, Q2, FOLLOW, FOLLOW, OKAY, Q3, FOLLOW, FOLLOW,
                    script.CLOSING]
        self.assertEqual(self.spoken(), expected)
        self.assertEqual(len(self.prompts), 6, "two Gemini calls per question, none after the last answer")
        await self.until(lambda: self.controller.state == RESTING)
        await asyncio.sleep(0.05)
        self.assertFalse(self.gui.golem.awake, "closing line -> sleep()")
        self.assertFalse(self.conv.session_active)

    async def test_followup_directions_and_no_call_after_the_last_answer(self):
        await self.build(answers(3), questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(len(self.prompts), 2)
        first, second = (p[-1].parts[-1].text for p in self.prompts)
        self.assertIn(FOLLOWUPS["Q1"][0], first)
        self.assertNotIn(FOLLOWUPS["Q1"][1], first)
        self.assertIn(FOLLOWUPS["Q1"][1], second)
        self.assertIn(answers(3)[0][0], first, "the instruction carries this round's answer")
        self.assertIn(answers(3)[1][0], second)
        self.assertFalse(any(answers(3)[2][0] in p[-1].parts[-1].text for p in self.prompts),
                         "the last answer is never sent to Gemini")
        self.assertEqual(self.events("followup"), [f"Q1 followup 1: {FOLLOWUPS['Q1'][0]}",
                                                   f"Q1 followup 2: {FOLLOWUPS['Q1'][1]}"])
        self.assertNotIn("Thank", " ".join(self.spoken()[:-1]), "the only thank-you is the closing line")

    async def test_rounds_setting(self):
        await self.build(answers(3), rounds=1, questions=questions(0, 0, 0))
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, OKAY, Q2, OKAY, Q3, script.CLOSING])
        self.assertEqual(self.prompts, [], "rounds=1: no follow-ups, no Gemini at all")

    async def test_two_rounds(self):
        await self.build(answers(2), rounds=2, questions=questions(1))
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, FOLLOW, script.CLOSING])
        self.assertIn("direction 1.1", self.prompts[0][-1].parts[-1].text)

    async def test_no_transition_line_when_empty(self):
        await self.build(answers(2), rounds=1, questions=questions(0, 0))
        self.conv.transition_line = ""
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, Q2, script.CLOSING])

    def test_followup_count_must_match_rounds(self):
        validate_questions(script.QUESTIONS, script.ROUNDS)   # the real script is consistent
        with self.assertRaisesRegex(ValueError, "Q2 has 1 followups"):
            validate_questions(questions(2, 1), 3)
        with self.assertRaisesRegex(ValueError, "Q1"):
            InterviewConversation(None, None, condition="normal", participant="P01", rounds=2,
                                  questions=script.QUESTIONS, api_key="offline-test")

    async def test_instruction_is_sent_but_not_stored(self):
        await self.build(answers(3), questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        last = self.prompts[-1][-1].parts[-1].text
        self.assertIn(Q1, last, "the instruction carries the current question")
        self.assertIn("(2)", last, "... and the participant's answer")
        self.assertIn("25 English words", last)
        history = [p.text for c in self.conv.history for p in c.parts]
        self.assertFalse(any("Interview question" in t for t in history), "no instructions in the history")
        self.assertIn(answers(3)[0][0], history)
        self.assertIn(answers(3)[2][0], history, "the last answer is kept too")
        self.assertIn(FOLLOW, history)
        roles = [c.role for c in self.prompts[-1]]
        self.assertTrue(all(a != b for a, b in zip(roles, roles[1:])), "same-role neighbours are merged")

    async def test_listen_settings(self):
        await self.build(answers(1), rounds=1, questions=questions(0))
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.furhat.listen_kwargs["end_speech_timeout"], script.END_SPEECH_TIMEOUT_S)
        phrases = self.furhat.listen_config["phrases"]
        self.assertNotIn("golem mode", phrases, "no voice mode switching in the experiment")
        self.assertIn("skip", phrases)
        self.assertIn("repeat", phrases)


class SkipTests(ExperimentRig):
    async def run_until_q2(self, listens, **kw):
        await self.build(listens, questions=script.QUESTIONS[:2], **kw)
        await self.walk_in()
        await self.until(lambda: Q2 in self.spoken())

    async def test_short_skip_word(self):
        await self.run_until_q2([("Um, can we skip this one please?", 2.0)])
        self.assertEqual(self.spoken()[-3:], [Q1, script.SKIP_LINE, Q2])
        self.assertEqual(self.prompts, [], "a skip word needs no Gemini call")
        self.assertTrue(self.events("skip")[0].startswith("Q1: keyword"))

    async def test_passed_is_not_a_skip(self):
        await self.build([("I passed my exam last week.", 2.0)], questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: FOLLOW in self.spoken())
        self.assertNotIn(script.SKIP_LINE, self.spoken())

    async def test_model_skip_flag(self):
        await self.build([("Honestly that's something I would really rather keep to myself today", 2.0)],
                         questions=script.QUESTIONS[:2])
        self.model = [reply("", skip=True)]
        await self.walk_in()
        await self.until(lambda: Q2 in self.spoken())
        self.assertEqual(self.spoken()[-3:], [Q1, script.SKIP_LINE, Q2])
        self.assertEqual(self.events("skip"), ["Q1: model"])

    async def test_nothing_to_say_is_skipped_by_the_model(self):
        await self.build([("No, not really.", 2.0)], questions=script.QUESTIONS[2:3])
        self.model = [reply("", skip=True)]
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken()[-3:], [Q3, script.SKIP_LINE, script.CLOSING])
        self.assertIn("No, not really", self.prompts[0][-1].parts[-1].text)
        self.assertIn("set skip to true", self.prompts[0][-1].parts[-1].text)
        self.assertEqual(self.events("skip"), ["Q3: model"])

    async def test_silence_prompt_then_skip(self):
        await self.run_until_q2([SILENCE] * (2 * SILENT_LISTENS))
        self.assertEqual(self.spoken()[-4:], [Q1, script.SILENCE_PROMPT, script.SKIP_LINE, Q2])
        self.assertEqual(self.events("skip"), ["Q1: silence"])

    async def test_answer_after_silence_prompt_counts(self):
        await self.build([SILENCE] * SILENT_LISTENS + [("Well, I cooked dinner for my family.", 2.0)],
                         questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: FOLLOW in self.spoken())
        self.assertEqual(self.spoken()[-3:], [Q1, script.SILENCE_PROMPT, FOLLOW])

    async def test_experimenter_skip(self):
        await self.build([], questions=script.QUESTIONS[:2])   # the participant says nothing yet
        await self.walk_in()
        await self.until(lambda: Q1 in self.spoken())
        await asyncio.sleep(0.05)
        out = await self.experiment.command("skip")
        self.assertIn("Q1", out)
        await self.until(lambda: Q2 in self.spoken())
        self.assertEqual(self.spoken()[-3:], [Q1, script.SKIP_LINE, Q2])
        self.assertEqual(self.events("skip"), ["Q1: experimenter"])

    async def test_skip_words(self):
        for text in ("skip", "Skip.", "pass", "I'll pass", "next question please", "I'd rather not say",
                     "I prefer not to answer that", "I don't want to answer this one", "uh skip it",
                     "can we skip the question"):
            self.assertTrue(is_skip_request(text), text)
        for text in ("I passed my exam", "I skip breakfast most days", "My friend passed away last year",
                     "I would rather not have gone to work but I did it anyway because I had to",
                     "We played the next question game", "", "it was nice"):
            self.assertFalse(is_skip_request(text), text)


class RepeatTests(ExperimentRig):
    OF_COURSE = script.REPEAT_PREFIX

    async def test_repeat_the_question(self):
        path = os.path.join(tempfile.mkdtemp(), "study.db")
        await self.build([("Sorry, can you repeat that?", 1.0)] + answers(3), questions=script.QUESTIONS[:1], db=path)
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, self.OF_COURSE, Q1, FOLLOW, FOLLOW, script.CLOSING],
                         "the request is not an answer: still three answers after it")
        self.assertEqual(len(self.prompts), 2, "a repeat needs no Gemini call")
        self.assertEqual(self.events("repeat"), ["Q1 round 1: 1/2 (participant)"])
        await self.conv.stop()
        await asyncio.wait({self.task}, timeout=2)
        self.log.close()
        self.log = None
        rows = sqlite3.connect(path).execute(
            "SELECT role, source, round FROM messages WHERE source LIKE 'repeat%' OR source = 'asr' ORDER BY id").fetchall()
        self.assertEqual(rows[:4], [("user", "repeat_request", 0), ("robot", "repeat", 0), ("robot", "repeat", 0),
                                    ("user", "asr", 1)], "the request is logged apart from the answers")

    async def test_repeat_the_follow_up_word_for_word(self):
        await self.build(answers(1) + [("Pardon?", 1.0)] + answers(2), questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, FOLLOW, self.OF_COURSE, FOLLOW, FOLLOW, script.CLOSING])
        self.assertEqual(len(self.prompts), 2, "the follow-up is repeated, not regenerated")
        self.assertEqual(self.events("repeat"), ["Q1 round 2: 1/2 (participant)"])

    async def test_at_most_two_repeats(self):
        sorry = ("What?", 1.0)
        await self.build([sorry, sorry, sorry, sorry] + answers(3), questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        o = self.OF_COURSE
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, o, Q1, o, Q1, script.REPEAT_LIMIT_LINE, script.REPEAT_LIMIT_LINE,
                                         FOLLOW, FOLLOW, script.CLOSING])
        self.assertEqual(self.events("repeat")[2:], ["Q1 round 1: limit reached (participant)"] * 2)

    async def test_the_limit_is_per_answer(self):
        sorry = ("Sorry?", 1.0)
        await self.build([sorry, sorry, answers(1)[0], sorry, sorry] + answers(2), questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertNotIn(script.REPEAT_LIMIT_LINE, self.spoken())
        self.assertEqual(self.spoken().count(self.OF_COURSE), 4)

    async def test_experimenter_repeat(self):
        await self.build([], questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: Q1 in self.spoken() and self.conv._listen_future is not None)
        out = await self.experiment.command("repeat")
        self.assertIn("Q1", out)
        await self.until(lambda: self.spoken().count(Q1) == 2)
        self.assertEqual(self.spoken()[-3:], [Q1, self.OF_COURSE, Q1])
        self.assertEqual(self.events("repeat"), ["Q1 round 1: 1/2 (experimenter)"])

    async def test_pause_after_of_course(self):
        await self.build([("Sorry?", 1.0)], questions=script.QUESTIONS[:1])
        self.conv.pause_s = 0.3
        times = []
        speak = self.furhat.request_speak_text

        async def timed(text, *a, **kw):
            times.append(asyncio.get_running_loop().time())
            await speak(text, *a, **kw)
        self.furhat.request_speak_text = timed
        await self.walk_in()
        await self.until(lambda: self.spoken().count(Q1) == 2)
        self.assertEqual(self.spoken()[-2:], [self.OF_COURSE, Q1])
        self.assertGreaterEqual(times[-1] - times[-2], 0.3)

    def test_repeat_words(self):
        for text in ("repeat", "Repeat, please.", "Sorry?", "Pardon?", "What?", "Excuse me?", "Come again?",
                     "Sorry, can you repeat that?", "Could you please repeat the question?",
                     "Um, can you say that again?", "I didn't catch that", "What was the question?"):
            self.assertTrue(is_repeat_request(text), text)
            self.assertFalse(is_skip_request(text), text)
        for text in ("I had to repeat the exam", "Sorry, I was busy all week", "I didn't get the job",
                     "What a week", "What I did was go hiking with friends",
                     "My teacher asked us to repeat the lesson every day", "", "skip"):
            self.assertFalse(is_repeat_request(text), text)


class RobustnessTests(ExperimentRig):
    async def test_tracking_lost_and_found_during_a_listen(self):
        """Real-robot crash: set_visitor_close(True) resets the silence timer to None mid-listen."""
        await self.build([], questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: Q1 in self.spoken() and self.conv._listen_future is not None)
        self.conv.set_visitor_close(False)   # tracking lost ...
        self.conv.set_visitor_close(True)    # ... and found again
        self.furhat.script = [SILENCE] * SILENT_LISTENS
        self.conv._listen_future.set_result("")   # the open listen ends with nothing heard
        await self.until(lambda: script.SILENCE_PROMPT in self.spoken())
        self.assertFalse(self.task.done(), "run() must keep running")
        self.assertEqual(self.events("error"), [])

    async def test_silence_timing(self):
        self.assertEqual(SILENT_LISTENS, 3, "prompt after ~15 s, skip ~15 s later (5 s listens)")
        await self.build([SILENCE] * (SILENT_LISTENS - 1), questions=script.QUESTIONS[:1])
        await self.walk_in()
        await self.until(lambda: self.furhat.script == [])
        await asyncio.sleep(0.1)
        self.assertNotIn(script.SILENCE_PROMPT, self.spoken(), "10 s of silence is not enough")

    async def test_error_in_a_round_continues_with_the_next_round(self):
        await self.build(answers(3), questions=script.QUESTIONS[:1])
        original, calls = self.conv._model_turn, []

        async def broken_once(*a, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("simulated bug")
            return await original(*a, **kw)
        self.conv._model_turn = broken_once
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, FOLLOW, script.CLOSING],
                         "round 1 is lost, rounds 2 and 3 go on")
        self.assertEqual(self.events("error"), ["Q1 round 1: RuntimeError: simulated bug"])
        self.assertFalse(self.task.done())

    async def test_error_in_a_question_continues_with_the_next_question(self):
        await self.build(answers(3), questions=script.QUESTIONS[:2])
        original, calls = self.conv._listen_turn, []

        async def broken_once(*a, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("listen broke")
            return await original(*a, **kw)
        self.conv._listen_turn = broken_once
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, Q2, FOLLOW, FOLLOW, script.CLOSING],
                         "Q1 is lost (no transition line), Q2 goes on")
        self.assertEqual(self.events("error"), ["Q1: RuntimeError: listen broke"])

    async def test_short_tracking_loss_keeps_the_interview(self):
        await self.build([], questions=script.QUESTIONS[:1])
        self.assertEqual(self.controller.config.same_visitor_s, script.LEAVE_GRACE_S)
        await self.walk_in()
        await self.until(lambda: Q1 in self.spoken())
        await self.state("none", "person_left")
        self.furhat.now += 10                                    # gone 10 s: < LEAVE_GRACE_S
        await self.state("interaction", "person_entered", user="u2")
        self.furhat.now += 10
        await self.state("interaction")
        self.assertEqual(self.controller.state, AWAKE)
        self.assertEqual(self.spoken().count(INTRO_N[0]), 1, "no second introduction")
        self.assertNotIn(script.WELCOME_BACK, self.spoken())


class PaceTests(ExperimentRig):
    async def test_pause_between_fixed_lines_only(self):
        await self.build(answers(2), rounds=1, questions=questions(0, 0))
        self.conv.pause_s = 0.3
        times = []
        speak = self.furhat.request_speak_text

        async def timed(text, *a, **kw):
            times.append((asyncio.get_running_loop().time(), text))
            await speak(text, *a, **kw)
        self.furhat.request_speak_text = timed
        await self.walk_in()
        await self.until(lambda: self.conv.finished, timeout=5)
        gaps = {text: round(t - prev, 2) for (prev, _), (t, text) in zip(times, times[1:])}
        self.assertEqual([t for _, t in times], [*INTRO_N, Q1, OKAY, Q2, script.CLOSING])
        for text in (*INTRO_N[1:], Q1, Q2):   # a fixed line right after a fixed line
            self.assertGreaterEqual(gaps[text], 0.3, text)
        for text in (OKAY, script.CLOSING):   # right after the participant's answer
            self.assertLess(gaps[text], 0.3, text)


class GeminiFallbackTests(ExperimentRig):
    async def test_error_timeout_and_empty_use_fixed_lines(self):
        await self.build(answers(6), questions=script.QUESTIONS[:2])
        self.conv.reply_timeout_s = 0.1
        self.model = [RuntimeError("boom"), ("slow", 1.0), ""]   # error, timeout, empty (API error)
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        fallback = script.FALLBACK_FOLLOWUP
        self.assertEqual(self.spoken(), [*INTRO_N, Q1, fallback, fallback, OKAY, Q2, fallback, FOLLOW,
                                         script.CLOSING])
        self.assertEqual(len(self.events("fallback")), 3)
        self.assertEqual(self.events("followup"), [f"Q2 followup 2: {FOLLOWUPS['Q2'][1]}"],
                         "followup events only for lines Gemini wrote")

    async def test_filler_while_waiting(self):
        await self.build(answers(2), rounds=2, questions=questions(1))
        self.conv.filler_delay_s = 0.05
        self.model = [("slow", 0.2)]
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken()[len(INTRO_N):len(INTRO_N) + 3], [Q1, "Hmm...", FOLLOW])

    async def test_concern(self):
        await self.build(answers(1, "Lately I sometimes think about hurting myself"), questions=script.QUESTIONS[:2])
        self.model = [reply("I'm really sorry you're carrying that.", emotion="solemn", concern=True)]
        await self.walk_in()
        await self.until(lambda: Q2 in self.spoken())
        self.assertEqual(self.spoken()[-3:], [Q1, "I'm really sorry you're carrying that.", Q2])
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("P01", self.alerts[0])


class WakeTests(ExperimentRig):
    async def far_for(self, seconds):
        await self.state("far", "person_entered")
        for _ in range(int(seconds)):
            self.furhat.now += 1
            await self.state("far")

    async def test_normal_does_not_summon(self):
        await self.build([], condition="normal")
        await self.far_for(15)
        self.assertEqual(self.controller.state, DORMANT)
        self.assertEqual(self.spoken(), [])
        await self.state("interaction")
        await self.until(lambda: INTRO_N[0] in self.spoken())
        self.assertEqual(self.controller.state, AWAKE)

    async def test_golem_summons(self):
        await self.build([], condition="golem")
        await self.far_for(3)
        self.assertEqual(self.controller.state, SUMMONING)
        self.assertEqual(self.spoken(), [script.SUMMON_LINES[0]])
        for _ in range(10):   # still in the far zone 10 s later: the second line
            self.furhat.now += 1
            await self.state("far")
        self.assertEqual(self.spoken(), list(script.SUMMON_LINES[:2]))
        await self.state("interaction")
        await self.until(lambda: INTRO_G[-1] in self.spoken())
        summons = len(script.SUMMON_LINES[:2])
        self.assertEqual(self.spoken()[summons:summons + len(INTRO_G)], list(INTRO_G))

    def test_experiment_summon_lines(self):
        self.assertNotEqual(script.SUMMON_LINES, SUMMON_LINES, "the experiment has its own lines")
        for line in script.SUMMON_LINES:
            for banned in ("Golem", " I ", "I'm", "I shall"):
                self.assertNotIn(banned, line)
        self.assertEqual(interaction_config("golem").summon_lines, script.SUMMON_LINES)

    async def test_no_wake_after_finish_until_next(self):
        await self.build(answers(1), rounds=1, questions=questions(0))
        await self.walk_in()
        await self.until(lambda: self.controller.state == RESTING)
        said = len(self.spoken())
        await self.state("far")                 # step back ...
        await self.state("interaction")         # ... and come close again
        self.assertEqual(self.controller.state, RESTING)
        await self.state("none", "person_left")
        self.furhat.now += script.LEAVE_GRACE_S + 1
        await self.state("none")
        self.assertEqual(self.controller.state, DORMANT)
        await self.state("interaction", "person_entered", user="u2")
        self.furhat.now += 3
        await self.state("interaction")
        self.assertEqual(self.controller.state, DORMANT, "finished: stays asleep until next")
        self.assertEqual(len(self.spoken()), said)
        out = await self.experiment.command("next P02")
        self.assertIn("P02", out)
        await self.state("interaction")
        self.assertEqual(self.controller.state, DORMANT, "the person already there is not the new participant")
        self.furhat.script = answers(1)
        await self.state("none", "person_left", user="u2")
        await self.state("interaction", "person_entered", user="u3")
        await self.until(lambda: self.conv.finished)
        self.assertEqual(self.spoken()[said:], [*INTRO_N, Q1, script.CLOSING])
        self.assertEqual(self.conv.participant, "P02")

    async def test_left_mid_interview_resumes_current_question(self):
        await self.build(answers(1), questions=script.QUESTIONS[:2])
        await self.walk_in()
        await self.until(lambda: FOLLOW in self.spoken())
        await asyncio.sleep(0.05)
        await self.state("none", "person_left")
        self.furhat.now += script.LEAVE_GRACE_S + 1
        await self.state("none")
        self.assertEqual(self.controller.state, DORMANT)
        await self.until(lambda: not self.conv.session_active)
        said = len(self.spoken())
        self.furhat.script = answers(3)
        await self.state("interaction", "person_entered", user="u2")
        await self.until(lambda: Q2 in self.spoken()[said:])
        self.assertEqual(self.spoken()[said:said + 6], [script.WELCOME_BACK, Q1, FOLLOW, FOLLOW, OKAY, Q2],
                         "no introduction again; the current question starts over")
        self.assertNotIn(INTRO_N[0], self.spoken()[said:])

    async def test_status_command(self):
        await self.build([], questions=script.QUESTIONS[:1])
        out = await self.experiment.command("status")
        self.assertIn("P01", out)
        self.assertIn("DORMANT", out)
        self.assertIn("Unknown command", await self.experiment.command("golem"))


class ConditionTests(unittest.TestCase):
    def test_scenarios_differ_only_in_name_and_led(self):
        normal, golem = make_scenario("normal"), make_scenario("golem")
        self.assertEqual(dataclasses.replace(normal, name=golem.name, led_frames=golem.led_frames), golem)
        self.assertNotEqual(normal.led_frames, golem.led_frames)
        self.assertIsNone(normal.furhat_gender, "startup voice, not the golem male voice")
        self.assertEqual(ExperimentScenarioManager("normal").instruction_text(),
                         ExperimentScenarioManager("golem").instruction_text())

    def test_interaction_configs_differ_only_in_summon_and_led(self):
        normal, golem = interaction_config("normal"), interaction_config("golem")
        self.assertFalse(normal.summon)
        self.assertTrue(golem.summon)
        self.assertEqual(dataclasses.replace(normal, summon=True, dormant_led=golem.dormant_led), golem)
        self.assertNotEqual(normal.dormant_led, InteractionConfig().dormant_led, "no brown ember")
        self.assertEqual(golem.same_visitor_s, 15.0)
        self.assertIsNone(golem.opening_cue, "no clothing line")

    def test_demo_defaults_unchanged(self):
        config = InteractionConfig()
        self.assertTrue(config.summon)
        self.assertTrue(config.rewake_after_rest)
        self.assertEqual(config.dormant_led, "#140802")
        self.assertIsNotNone(config.opening_cue)
        self.assertEqual(config.summon_lines, SUMMON_LINES, "lab demo keeps its summon lines")
        self.assertEqual(config.same_visitor_s, 5.0, "lab demo keeps the 5 s grace")


class DatabaseTests(ExperimentRig):
    async def test_reused_id_gives_a_warning_but_does_not_block(self):
        path = os.path.join(tempfile.mkdtemp(), "study.db")
        await self.build([], questions=script.QUESTIONS[:1], db=path)
        await asyncio.sleep(0.1)   # P01's session is written by run()
        out = await self.experiment.command("next P01")
        self.assertIn("WARNING: P01 already has 1 session(s)", out)
        self.assertIn("Now P01", out, "the switch still happens")
        await asyncio.sleep(0.1)
        await self.conv.stop()
        await asyncio.wait({self.task}, timeout=2)
        self.log.close()
        self.log = None
        rows = sqlite3.connect(path).execute("SELECT participant_id FROM sessions").fetchall()
        self.assertEqual(rows, [("P01",), ("P01",)])


    async def test_participant_question_and_round_are_logged(self):
        path = os.path.join(tempfile.mkdtemp(), "study.db")
        await self.build(answers(2) + [("skip", 1.0)], rounds=2, questions=questions(1, 1), db=path)
        self.model = [reply("", skip=False)]   # first reply unusable -> fallback event
        await self.walk_in()
        await self.until(lambda: self.conv.finished)
        await self.until(lambda: self.controller.state == RESTING)
        out = await self.experiment.command("next P02")
        self.assertNotIn("WARNING", out, "P02 is new")
        await asyncio.sleep(0.2)
        self.assertEqual(self.log.participant_id, "P02", "next <ID> sets the log's participant")
        await self.conv.stop()
        await asyncio.wait({self.task}, timeout=2)
        self.log.close()
        self.log = None
        db = sqlite3.connect(path)
        sessions = db.execute("SELECT id, participant_id, condition, ended_at FROM sessions ORDER BY id").fetchall()
        self.assertEqual([(p, c) for _, p, c, _ in sessions], [("P01", "normal"), ("P02", "normal")])
        self.assertTrue(all(ended for *_, ended in sessions), "both sessions are closed")
        times = [t for (t,) in db.execute("SELECT t FROM messages WHERE session_id=? ORDER BY id", (sessions[0][0],))]
        self.assertTrue(all(t is not None for t in times) and times == sorted(times), "t since the session start")
        first = sessions[0][0]
        rows = db.execute("SELECT role, source, question, round, text FROM messages WHERE session_id=? ORDER BY id",
                          (first,)).fetchall()
        self.assertEqual([(r[0], r[1], r[2], r[3]) for r in rows], [
            *[("robot", "intro", None, None)] * len(INTRO_N),
            ("robot", "question", "Q1", 0),
            ("user", "asr", "Q1", 1), ("robot", "reply", "Q1", 1),
            ("user", "asr", "Q1", 2),
            ("robot", "transition", None, None),
            ("robot", "question", "Q2", 0),
            ("user", "asr", "Q2", 1), ("robot", "skip", "Q2", 1),
            ("robot", "closing", None, None),
        ])
        self.assertEqual(next(r[4] for r in rows if r[1] == "reply"), script.FALLBACK_FOLLOWUP)
        events = db.execute("SELECT type, detail FROM events WHERE session_id=? ORDER BY id", (first,)).fetchall()
        kinds = [t for t, _ in events]
        self.assertEqual([d for t, d in events if t == "question"], ["Q1", "Q2"])
        self.assertIn("fallback", kinds)
        self.assertIn(("skip", "Q2: keyword: skip"), events)


if __name__ == "__main__":
    unittest.main()
