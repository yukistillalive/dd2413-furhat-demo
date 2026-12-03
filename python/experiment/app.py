"""Experiment mode: python main.py --experiment normal|golem --participant P01 --log-db study.db

Builds the same modules as the lab demo (Furhat client, scenario, GUI layer, vision,
interaction controller, log) with the experiment's configuration, and reads the
experimenter's terminal commands:

    next <ID>   new participant: new log session, interview from the start, robot DORMANT
    skip        skip the current question
    repeat      say the last question (or follow-up) again
    status      print participant, question, round, robot state
"""
import asyncio
import signal

from furhat_realtime_api import AsyncFurhatClient

from debug_hub import DebugHub
from gui import GolemGUI
from interaction import InteractionController
from store import ConversationLog
from vision import VisionModule
from vision.perception_state import PerceptionConfig

from . import script
from .conditions import ExperimentScenarioManager, interaction_config
from .interview import InterviewConversation

HELP = "Commands: next <ID> | skip | repeat | status | help"


def reused_id_warning(log: ConversationLog | None, participant: str) -> str:
    """A warning when the log already has sessions for this ID (typo or reused ID).
    Only printed: the experimenter is at the terminal, nothing waits for an answer."""
    if log is None:
        return ""
    try:
        count = log.sessions_for(participant)
    except Exception:
        return ""
    if not count:
        return ""
    return (f"WARNING: {participant} already has {count} session(s) in {log.path}. "
            f"Check the ID; type `next <ID>` again with the right one if this is a mistake.")


class Experiment:
    """The running experiment: what the terminal commands act on."""

    def __init__(self, conversation: InterviewConversation, controller: InteractionController):
        self.conversation = conversation
        self.controller = controller

    async def command(self, line: str) -> str:
        """Run one terminal command and return the text to print."""
        parts = line.strip().split()
        if not parts:
            return ""
        name, args = parts[0].lower(), parts[1:]
        if name == "next":
            if len(args) != 1:
                return "Usage: next <ID>   e.g. next P02"
            return await self.next_participant(args[0])
        if name == "skip":
            if self.conversation.request_skip():
                return f"Skipping {self.conversation.question_id}."
            return "Nothing to skip: the robot is not in a question right now."
        if name == "repeat":
            if self.conversation.request_repeat():
                return f"Repeating the last question of {self.conversation.question_id}."
            return "Nothing to repeat: the robot is not in a question right now."
        if name == "status":
            return self.status()
        if name in ("help", "?"):
            return HELP
        return f"Unknown command {line.strip()!r}. {HELP}"

    async def next_participant(self, participant: str) -> str:
        old = self.conversation.participant
        warning = reused_id_warning(self.conversation.log, participant)   # before the new session
        self.controller.reset(f"next participant {participant}")
        await self.conversation.new_participant(participant)
        text = (f"Participant {old} closed. Now {participant} ({self.conversation.condition}). "
                f"The robot sleeps until {participant} walks up to it (someone already standing "
                f"there must leave the camera view first).")
        return f"{warning}\n[experiment] {text}" if warning else text

    def status(self) -> str:
        s = self.conversation.status()
        return (f"participant {s['participant']} ({s['condition']}) | robot {self.controller.state}"
                f" | question {s['question']} ({s['question_number']}) round {s['round']}"
                f" | intro {'done' if s['intro_done'] else 'not yet'}"
                f" | {'FINISHED' if s['finished'] else ('talking' if s['talking'] else 'not talking')}"
                f" | visitor {'present' if self.controller.visitor_present else 'none'}")


async def _terminal(experiment: Experiment, stop_event: asyncio.Event):
    print(HELP)
    while not stop_event.is_set():
        try:
            line = await asyncio.to_thread(input, "")
        except (EOFError, KeyboardInterrupt):
            await experiment.conversation.stop()
            return
        if stop_event.is_set():
            return
        try:
            reply = await experiment.command(line)
        except Exception as e:
            reply = f"Command failed: {e}"
        if reply:
            print(f"[experiment] {reply}", flush=True)


async def run_experiment(args):
    condition = args.experiment
    furhat = AsyncFurhatClient(args.host, auth_key=args.auth_key)
    try:
        await furhat.connect()
    except Exception as e:
        print(f"Failed to connect to Furhat on {args.host}: {e}")
        return

    scenario = ExperimentScenarioManager(condition)
    scenario.bind(furhat)
    gui = GolemGUI(furhat)
    gui.face.led_allowed = lambda: not scenario.owns_led()   # the breathing LED owns the ring
    scenario.builtin_blinking = False                        # only the GUI idle layer blinks
    await scenario.apply()
    await gui.start(panel_port=args.gui_port, awake=False)

    # --log-db and --participant are required with --experiment (main.py): no console question.
    log = ConversationLog(args.log_db, participant_id=args.participant)
    warning = reused_id_warning(log, args.participant)
    hub = DebugHub(port=args.debug_ui_port) if args.debug_ui else None
    if hub:
        await hub.start()
    conversation = InterviewConversation(
        furhat, scenario, condition=condition, participant=args.participant, rounds=args.rounds,
        model=args.model, debug=args.debug, log=log, hub=hub, gui=gui)

    # Distance only: the camera stream is not started and no frame goes to Gemini.
    vision = VisionModule(furhat, debug=args.debug, camera_enabled=False,
                          config=PerceptionConfig(enter_distance_m=args.enter_distance,
                                                  exit_distance_m=args.exit_distance, distance_unit="m"))
    controller = InteractionController(
        furhat, gui, conversation, scenario, config=interaction_config(condition), store=log,
        can_wake=lambda: not conversation.finished)
    await controller.start()
    vision.add_state_listener(controller.on_state)
    experiment = Experiment(conversation, controller)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(conversation.stop()))

    print(f"EXPERIMENT  condition={condition}  participant={args.participant}  rounds={args.rounds}"
          f"  questions={len(script.QUESTIONS)}  log={args.log_db}")
    print(f"The robot sleeps until someone comes within {args.enter_distance} m"
          f"{' (summoning ritual from the far zone)' if script.SUMMON[condition] else ''}. Ctrl+C to stop.")
    if warning:
        print(warning)
    commands = None
    try:
        await vision.start()
        commands = asyncio.create_task(_terminal(experiment, conversation.stop_event))
        await conversation.run()
    except Exception as e:
        print(f"Error in main loop: {e}")
    finally:
        print("Shutting down...")
        if commands:
            commands.cancel()
        await controller.stop()
        try:
            await scenario.aclose()
        except Exception:
            pass
        try:
            await vision.stop()
        except Exception:
            pass
        await gui.stop()
        await furhat.disconnect()
        if hub:
            await hub.stop()
        log.close()
