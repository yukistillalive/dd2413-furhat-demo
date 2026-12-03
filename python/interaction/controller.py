"""InteractionController: the "decide" step between vision and behaviour.

Perception (vision/) says WHO is there and HOW FAR (zone "far" / "interaction",
events person_entered / person_left). This class turns that into one of three
states and tells the behaviour layers what to do:

    DORMANT    nobody there. Eyes closed, LED dim, conversation silent.
    SUMMONING  someone waited >= 1.5 s in the far zone. Half-awake ("serene"),
               one slow line asking them to come closer (max 2, 10 s apart).
    AWAKE      someone is in the interaction zone. awaken(), "warm", an opening
               line about one visible clothing item, then normal conversation.
    RESTING    the visitor stayed silent (~20 s): the conversation said farewell
               and ended. Asleep like DORMANT, but this visitor is still there, so
               the far zone does not summon. Stepping out of the interaction zone
               and back in wakes the Golem again with a short "you have returned".

    DORMANT --far >= 1.5 s--> SUMMONING --interaction zone--> AWAKE
    DORMANT --interaction zone (no far wait)----------------> AWAKE
    AWAKE --silence farewell (conversation.on_rest)---------> RESTING
    RESTING --far zone, then interaction zone again---------> AWAKE
    SUMMONING / AWAKE / RESTING --person_left, nobody back within 5 s--> DORMANT

Everything above is the default (InteractionConfig()). The experiment
(experiment/) changes it through config and a can_wake callback only:
summon=False skips SUMMONING (the far zone does nothing), summon_lines replaces
the summon lines, rewake_after_rest=False
keeps RESTING asleep, dormant_led sets the sleep light, and can_wake() returning
False keeps the robot asleep whatever the visitor does (interview finished).

Same-visitor rule: person_left does not put the Golem to sleep at once. It
waits 5 s; if someone is confirmed in that window they are the same visitor
(the robot's user id can change when a person moves) and the current state
simply continues: no sleep, no awaken, no new summon line or greeting.

on_state() only decides; it never waits for the robot. Robot actions run in
one background task at a time, and a newer transition cancels an older one.
"""
import asyncio
from dataclasses import dataclass
import time

from gui.expressions import perform

DORMANT, SUMMONING, AWAKE, RESTING = "DORMANT", "SUMMONING", "AWAKE", "RESTING"

SUMMON_LINES = (
    "Traveller... come closer. The Golem stirs.",
    "Do not be afraid... Step nearer, and I shall wake.",
)
OPENING_CUE = (
    "A visitor has just stepped close to you, and you are waking up. "
    "Greet them in one or two short sentences, in your own manner. "
    "Mention exactly one clothing item you can clearly see in the image, "
    "neutrally, by its colour or type only, for example 'your blue jacket'. "
    "Never comment on their body, face, looks, age, gender, or ethnicity. "
    "If no clothing item is clearly visible, do not mention clothing. "
    "End by inviting them to ask you something."
)
FALLBACK_GREETING = "I am awake... Welcome, traveller. Ask, and I shall answer."
RETURN_LINE = "You have returned, traveller... Ask, and I shall answer."
DORMANT_LED = "#140802"   # very dim ember while asleep or half-awake


@dataclass
class InteractionConfig:
    far_dwell_s: float = 1.5      # far-zone time before SUMMONING
    summon_repeat_s: float = 10.0  # gap between summon lines
    max_summons: int = 2
    same_visitor_s: float = 5.0    # grace after person_left before sleeping; back within it = same visitor
    # False: no SUMMONING at all. The far zone does nothing; the interaction zone wakes the robot.
    summon: bool = True
    # Opening passed to conversation.start_session() on a new AWAKE: a cue for Gemini
    # (with the camera frame), or None to speak fallback_greeting as is.
    opening_cue: str | None = OPENING_CUE
    fallback_greeting: str = FALLBACK_GREETING
    return_line: str = RETURN_LINE  # RESTING -> AWAKE
    # False: RESTING never wakes by stepping back and returning (only person_left -> DORMANT).
    rewake_after_rest: bool = True
    dormant_led: str = DORMANT_LED  # held while DORMANT, SUMMONING and RESTING
    # Spoken in SUMMONING: line 1 when it starts, line 2 after summon_repeat_s (max_summons lines).
    summon_lines: tuple[str, ...] = SUMMON_LINES

#记录这位访客：召唤了几次、上次什么时候、问候过没有
@dataclass
class Visitor:
    summons: int = 0
    last_summon_at: float | None = None
    greeted: bool = False


class InteractionController:
    def __init__(self, furhat, gui, conversation, scenario, config: InteractionConfig | None = None,
                 clock=time.monotonic, log=print, store=None, can_wake=None):
        self.furhat = furhat
        self.gui = gui
        self.conversation = conversation
        self.scenario = scenario
        self.config = config or InteractionConfig()
        # can_wake() False: stay asleep (no SUMMONING, no AWAKE) whatever the visitor does.
        self.can_wake = can_wake or (lambda: True)
        self.clock = clock
        self.log = log
        # Optional ConversationLog: one visit = person_entered until the Golem sleeps again.
        self.store = store
        self.state = DORMANT
        self.transitions: list[tuple[float, str, str, str]] = []   # (time, from, to, reason)
        self.visitor: Visitor | None = None
        self._last_seq = 0
        self._far_since: float | None = None
        self._left_at: float | None = None
        self._left_visitor: Visitor | None = None   # set only during the grace window
        self._visitor_close: bool | None = None     # last value sent to conversation.set_visitor_close
        self._stepped_back = False   # RESTING: the visitor has been in the far zone since resting
        conversation.on_rest = self.rest #告诉对话模块"沉默太久就叫我的 rest()"
        self._task: asyncio.Task | None = None

    # ---- lifecycle ----
#启动时进入沉睡；记录失败不会影响状态机
    async def start(self):
        """Put the robot in DORMANT. Call once before vision starts."""
        self.log("[interaction] DORMANT (start)")
        await self._act_dormant()

    def _record(self, name: str, *args, **kwargs):
        """Call a synchronous ConversationLog method. Logging must never break the controller."""
        if self.store is None:
            return
        try:
            getattr(self.store, name)(*args, **kwargs)
        except Exception as e:
            self.log(f"[interaction] log {name} failed: {e}")

    async def stop(self):
        self._record("end_visit", "shutdown")
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            await asyncio.wait({task})

    # ---- perception input (VisionModule.add_state_listener) ----
#视觉的入口，出错只打印，保持原状态
    async def on_state(self, state: dict):
        try:
            self.decide(state)
        except Exception as e:   # never let a bad snapshot kill the listener
            self.log(f"[interaction] decide failed, keeping {self.state}: {e}")
        # After decide(): a person_entered in this snapshot has opened the visit already
        self._record("log_perception", state, self.state)

#核心判断 core
    def decide(self, state: dict):
        now = self.clock()

        # ① 处理视觉模块发来的事件："来人了" / "人走了"
        self._handle_events(state.get("events") or [], now)
        # ② 人走后满 5 秒还没人回来 → 沉睡
        if self._left_visitor is not None and now - self._left_at >= self.config.same_visitor_s:
            # Grace window over and nobody came back: now really go to sleep.
            self._left_visitor = None
            self._go(DORMANT, f"nobody back {self.config.same_visitor_s:.0f} s after person_left", now)
        if state.get("status") != "ok":
            # stale or error: keep the current state, just do not start new timers
            self._far_since = None
            return
        visitor = self.visitor
        zone = state.get("zone")
        # ④ 告诉对话模块"访客在不在交互区"（只有在交互区才计算沉默时间）
        # The conversation prompts a silent visitor only while they stand in the interaction zone.
        close = visitor is not None and bool(state.get("target_visible")) and zone == "interaction"
        if close != self._visitor_close:
            self._visitor_close = close
            self.conversation.set_visitor_close(close)
        # ⑤ 现在没有访客 → 什么都不做，直接结束
        if visitor is None:
            self._far_since = None
            return
        # ⑥ 访客暂时看不见，或者区域未知 → 这次先不判断
        if not state.get("target_visible") or zone not in ("far", "interaction"):
            return
        if self.state in (DORMANT, RESTING) and not self.can_wake():
            self._far_since = None
            return

        # ⑦ 根据当前状态，决定要不要换状态
        if self.state == DORMANT: #睡眠
            if zone == "interaction":
                # Reached before 1.5 s in the far zone, otherwise we would be SUMMONING.
                self._go(AWAKE, "walked straight in", now)
            elif self.config.summon:  # far: wait for the dwell time
                if self._far_since is None:
                    self._far_since = now
                if now - self._far_since >= self.config.far_dwell_s:
                    self._go(SUMMONING, f"far for {now - self._far_since:.1f} s", now)
        elif self.state == SUMMONING: #召唤
            if zone == "interaction":
                self._go(AWAKE, "came close", now)
            elif (visitor.summons < self.config.max_summons and visitor.last_summon_at is not None
                  and now - visitor.last_summon_at >= self.config.summon_repeat_s):
                index = visitor.summons
                visitor.summons += 1
                visitor.last_summon_at = now
                self.log(f"[interaction] summon {index + 1}/{self.config.max_summons}")
                self._launch(self._act_summon_line, index)
        elif self.state == RESTING and self.config.rewake_after_rest:
            # Never summon here: this visitor already talked. Wake only after they
            # step out of the interaction zone (> exit distance) and come back in.
            if zone == "far" and not self._stepped_back:
                self._stepped_back = True
                self.log("[interaction] resting visitor stepped back")
            elif zone == "interaction" and self._stepped_back:
                self._go(AWAKE, "came back after stepping out", now)
        # AWAKE: only person_left (or the silence farewell, see rest()) ends it

#对话模块说完告别 → 苏醒变休息
    def rest(self, reason: str = "visitor silent after the prompt"):
        """conversation.on_rest: the conversation has ended its session (silence farewell,
        or in the experiment the closing line). Asleep, but the visitor is still there."""
        if self.state == AWAKE:
            self._go(RESTING, reason, self.clock())

    def reset(self, reason: str = "reset"):
        """Forget the current visitor and go DORMANT (experiment: next participant).

        Someone still standing in front of the robot does not count as a new visitor:
        the next person_entered (after they have left the camera view) does.
        """
        now = self.clock()
        self.visitor = None
        self._left_visitor = None
        self._far_since = None
        self._stepped_back = False
        if self.state != DORMANT:
            self._go(DORMANT, reason, now)
        else:
            self._record("end_visit", reason)

    @property
    def visitor_present(self) -> bool:
        return self.visitor is not None

    def _handle_events(self, events: list, now: float):
        if events and max(e.get("sequence", 0) for e in events) < self._last_seq:
            self._last_seq = 0   # VisionModule was restarted and numbering began again
        for event in events:
            seq = event.get("sequence", 0)
            if seq <= self._last_seq:
                continue
            self._last_seq = seq
            name = event.get("name")
            if name == "person_entered":
                self._on_person_entered(now, event.get("user_id"))
            elif name == "person_left":
                self._on_person_left(now, event.get("user_id"))

    def _on_person_entered(self, now: float, user_id):
        self._far_since = None
        if self._left_visitor is not None:   # still inside the grace window
            self.visitor = self._left_visitor
            self.log(f"[interaction] {user_id} back after {now - self._left_at:.1f} s: same visitor,"
                     f" staying {self.state}")
        else:
            self.visitor = Visitor()
            self.log(f"[interaction] new visitor {user_id}")
            self._record("start_visit", None if user_id is None else str(user_id),
                         self.scenario.scenario.name)
        self._left_visitor = None

    def _on_person_left(self, now: float, user_id):
        self._far_since = None
        if self.visitor is None:
            return
        if self.state == DORMANT:   # never summoned or greeted: nothing to keep
            self.visitor = None
            self._record("end_visit", "passed_by")
            return
        # Keep the state; sleep only if nobody is back within the grace window (see decide()).
        self._left_at = now
        self._left_visitor = self.visitor
        self.visitor = None   # pauses summon repeats while nobody is there
        self.log(f"[interaction] person_left {user_id}: staying {self.state},"
                 f" sleep in {self.config.same_visitor_s:.0f} s unless they come back")

    # ---- transitions ----
#换状态、打印原因、叫对应的 _act_ 去做
    def _go(self, new_state: str, reason: str, now: float):
        old = self.state
        if old == new_state:
            return
        self.state = new_state
        self._far_since = None
        self.transitions.append((now, old, new_state, reason))
        self.log(f"[interaction] {old} -> {new_state} ({reason})")
        self._record("log_transition", old, new_state, reason)
        if new_state == DORMANT:
            self._record("end_visit", "left")
        visitor = self.visitor
        if new_state == DORMANT:
            self._launch(self._act_dormant)
        elif new_state == SUMMONING:
            speak = visitor.summons == 0
            if speak:
                visitor.summons = 1
                visitor.last_summon_at = now
            self._launch(self._act_summoning, speak)
        elif new_state == RESTING:
            self._stepped_back = False
            self._launch(self._act_resting)
        elif new_state == AWAKE:
            visitor.greeted = True
            self._launch(self._act_awake, old == RESTING)
#后台执行，新动作取消旧动作
    def _launch(self, action, *args):
        """Run one robot action after cancelling the previous one."""
        previous = self._task

        async def runner():
            if previous and not previous.done():
                previous.cancel()
                await asyncio.wait({previous})
            try:
                await action(*args)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log(f"[interaction] action {action.__name__} failed: {e}")

        self._task = asyncio.create_task(runner())

    # ---- behaviour (what each state looks like on the robot) ----
#每个状态在机器人上的样子
    async def _act_dormant(self):
        await self.conversation.end_session()
        await self._quietly(self.furhat.request_speak_stop())
        await self.gui.golem.sleep()
        await self.scenario.hold_led(self.config.dormant_led)

    async def _act_summoning(self, speak: bool):
        # Half-awake: not awaken(). Eyes open just enough for the "serene" half-closed lids.
        await self.gui.face.open_eyes()
        await perform(self.gui.face, "serene")
        if speak:
            await self._act_summon_line(0)

    async def _act_summon_line(self, index: int):
        lines = self.config.summon_lines
        line = lines[index % len(lines)]
        self.log(f"Robot (summon): {line}")
        await self.furhat.request_speak_text(line, abort=True, wait=True)
        if self.store is not None:
            try:
                await self.store.log_message("robot", line, source="summon",
                                             mode=self.scenario.scenario.name)
            except Exception as e:
                self.log(f"[interaction] log summon line failed: {e}")

    async def _act_resting(self):
        # The conversation already spoke the farewell and ended; end_session() is a no-op then.
        await self.conversation.end_session()
        await self.gui.golem.sleep()
        await self.scenario.hold_led(self.config.dormant_led) #休息时的led

    async def _act_awake(self, returning: bool = False):
        await self._quietly(self.furhat.request_speak_stop())
        await self.scenario.release_led()
        await self.gui.golem.awaken()
        await self.gui.face.gaze_user()
        await perform(self.gui.face, "warm") #苏醒时的脸是warm
        if returning:
            # Same visitor woke a resting Golem: short fixed line, no clothing, keep the history.
            self.conversation.start_session(None, self.config.return_line, keep_history=True)
        else:
            self.conversation.start_session(self.config.opening_cue, self.config.fallback_greeting)

    async def _quietly(self, coro):
        try:
            await coro
        except Exception as e:
            self.log(f"[interaction] robot request failed: {e}")
