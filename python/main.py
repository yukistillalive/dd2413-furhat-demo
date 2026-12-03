"""Entry point: wires the backend modules together.

    python main.py --host <ROBOT_IP> --auth_key <KEY>

    conversation/  Gemini text -> Furhat TTS; Live audio path is parked
    store/         Conversation log       - SQLite transcript per participant (--log-db, --participant)
    debug_hub/     Debug hub              - live feed for ../debug-ui (--debug-ui)
    vision/        Vision Perception      - Furhat camera frames
    scenario/      Scenario Setting       - prompt -> WebSocket requests
    gui/           Golem behaviour layer  - face, gaze, LED, idle, tools, debug panel (--gui)
    interaction/   Interaction controller - visitor distance -> DORMANT/SUMMONING/AWAKE (--interaction)
    experiment/    Experiment mode        - fixed-question interview, normal vs golem (--experiment)
    demos/         the original standalone examples

Experiment:
    python main.py --experiment normal|golem --participant P01 --log-db study.db
"""
import argparse
import asyncio
import os
import signal
from pathlib import Path

from dotenv import load_dotenv
from furhat_realtime_api import AsyncFurhatClient

from conversation import RealtimeConversation
from conversation.realtime_conversation import TEXT_MODEL
from debug_hub import DebugHub, DEFAULT_PORT
from gui import GolemGUI
from interaction import InteractionController
from scenario import ScenarioManager, SCENARIOS
from store import ConversationLog
from vision import VisionModule
from vision.perception_state import PerceptionConfig

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)


def ask_participant(log: ConversationLog, given: str | None) -> str:
    """Participant ID for this run: from --participant, otherwise typed in the console.
    A reused ID is allowed only after confirming, so two people never share one ID by accident."""
    while True:
        pid = (given or input("Participant ID for this session: ")).strip()
        given = None
        if not pid:
            print("A participant ID is required when --log-db is set (Ctrl+C to quit).")
            continue
        existing = log.sessions_for(pid)
        if existing:
            answer = input(f"{pid} already has {existing} session(s) in {log.path}. "
                           f"Log another session for {pid}? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                continue
        return pid


async def main(args):
    # Conversation log: one session per run, tagged with the participant ID typed here.
    # Asked first, before anything connects or speaks.
    log = None
    if args.log_db:
        log = ConversationLog(args.log_db)
        log.participant_id = ask_participant(log, args.participant)
        print(f"Logging participant {log.participant_id} to {args.log_db}")

    furhat = AsyncFurhatClient(args.host, auth_key=args.auth_key)
    try:
        await furhat.connect()
    except Exception as e:
        print(f"Failed to connect to Furhat on {args.host}: {e}")
        if log:
            log.close()
        return

    # Scenario Setting module. Camera-on does not replace the chatbot persona;
    # it only adds a vision sentence inside the active behavior's prompt.
    if args.prompt:
        scenario = ScenarioManager.from_prompt(args.prompt)
        scenario.golem_face_id = args.golem_face
    else:
        name = args.scenario or "default"
        scenario = ScenarioManager(name, golem_face_id=args.golem_face)
    scenario.use_vision = not args.no_vision
    scenario.bind(furhat)

    # Golem behaviour layer + debug panel (see gui/INTEGRATION.md)
    gui = GolemGUI(furhat) if args.gui else None
    if gui:
        # One LED owner: while the behavior has an LED pattern (golem breathing), the
        # scenario owns the LED and GUI expressions leave it alone.
        gui.face.led_allowed = lambda: not scenario.owns_led()
        # Only the GUI idle layer blinks; Furhat's built-in blinking is switched off.
        scenario.builtin_blinking = False
    await scenario.apply()
    if gui:
        await gui.start(panel_port=args.gui_port, awake=not args.interaction)

    # Realtime Conversation module. The log and debug hub are optional.
    hub = DebugHub(port=args.debug_ui_port) if args.debug_ui else None
    if hub:
        await hub.start()
    conversation = RealtimeConversation(
        furhat, scenario, model=args.model, debug=args.debug, log=log, hub=hub, gui=gui,
        wait_for_session=args.interaction)

    # Vision Perception module, feeding frames into the conversation
    vision = None
    if not args.no_vision:
        config = None
        if args.interaction:
            config = PerceptionConfig(enter_distance_m=args.enter_distance,
                                      exit_distance_m=args.exit_distance, distance_unit="m")
        vision = VisionModule(furhat, frame_interval=args.frame_interval, debug=args.debug, config=config)
        # Frames are only kept locally; one goes to Gemini with the opening cue and each user turn.
        vision.add_frame_listener(conversation.send_video_frame)
        if hub:
            vision.add_frame_listener(hub.send_frame)

    # Interaction controller: perception state -> DORMANT / SUMMONING / AWAKE / RESTING
    controller = None
    if args.interaction:
        controller = InteractionController(furhat, gui, conversation, scenario, store=log)
        await controller.start()
        vision.add_state_listener(controller.on_state)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(conversation.stop()))

    print("Gemini writes each reply. Furhat TTS speaks it. Press Ctrl+C to stop.")
    if controller:
        print(f"Interaction mode: the Golem sleeps until someone comes within "
              f"{args.enter_distance} m (leaves the zone beyond {args.exit_distance} m).")
    print("Switch behavior by typing default or golem, or by saying exactly:")
    print("  golem mode    |    normal mode")
    try:
        if vision:
            await vision.start()
        commands = asyncio.create_task(_behavior_commands(scenario, conversation))
        await conversation.run()
        commands.cancel()
    except Exception as e:
        print(f"Error in main loop: {e}")
    finally:
        print("Shutting down...")
        if controller:
            await controller.stop()
        try:
            await scenario.aclose()
        except Exception:
            pass
        if vision:
            try:
                await vision.stop()
            except Exception:
                pass
        if gui:
            await gui.stop()
        await furhat.disconnect()
        if hub:
            await hub.stop()
        if log:
            log.close()


async def _behavior_commands(scenario: ScenarioManager, conversation: RealtimeConversation):
    aliases = {"1": "default", "2": "golem", "normal": "default"}
    while not conversation.stop_event.is_set():
        try:
            line = (await asyncio.to_thread(input, "")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            await conversation.stop()
            return
        if not line or conversation.stop_event.is_set():
            continue
        name = aliases.get(line, line)
        if name not in ("default", "golem"):
            print("Unknown behavior. Type default or golem.")
            continue
        try:
            changed = await scenario.switch(name)
        except Exception as e:
            print(f"Could not switch behavior: {e}")
            continue
        if not changed:
            print(f"Already in {name}.")
            continue
        conversation.request_reconnect()
        print(f"Switched to {name}. Furhat TTS will speak the next line in that voice.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=str, default=os.environ.get("FURHAT_HOST", "127.0.0.1"), help="Furhat robot IP address")
    parser.add_argument("--auth_key", type=str, default=os.environ.get("FURHAT_AUTH_KEY") or None, help="Authentication key for Realtime API")
    parser.add_argument("--model", type=str, default=TEXT_MODEL, help="Gemini text model. Default is TEXT_MODEL in realtime_conversation.py.")
    parser.add_argument("--scenario", type=str, choices=list(SCENARIOS), default=None, help="Starting behavior: default, golem, or vision")
    parser.add_argument("--golem-face", type=str, default=None, help="Exact Furhat face_id used by the golem behavior")
    parser.add_argument("--prompt", type=str, default=None, help="Custom system prompt, overrides --scenario")
    parser.add_argument("--no-vision", action="store_true", help="Run without the camera / vision module")
    parser.add_argument("--frame_interval", type=float, default=1.0, help="Seconds between camera frames sent to Gemini")
    parser.add_argument("--log-db", type=str, default=None, help="SQLite file for the text transcript (e.g. conversations.db)")
    parser.add_argument("--participant", type=str, default=None,
                        help="Participant ID for --log-db; asked in the console if omitted (required with --experiment)")
    parser.add_argument("--debug-ui", action="store_true", help="Stream camera and transcript to the debug-ui page on localhost")
    parser.add_argument("--debug-ui-port", type=int, default=DEFAULT_PORT, help=f"Port for --debug-ui (default {DEFAULT_PORT})")
    parser.add_argument("--gui", action="store_true", help="Enable the Golem behaviour layer and debug panel")
    parser.add_argument("--gui_port", type=int, default=8090, help="Port of the debug panel web page (8080 is used by the Furhat SDK)")
    parser.add_argument("--interaction", action="store_true", help="Golem reacts to visitor distance: sleeps, summons, wakes (requires --gui)")
    parser.add_argument("--enter-distance", type=float, default=1.2, help="Metres: closer than this starts the conversation (--interaction)")
    parser.add_argument("--exit-distance", type=float, default=1.5, help="Metres: farther than this leaves the interaction zone (--interaction)")
    parser.add_argument("--debug", action="store_true", help="Print debug info from the modules")
    parser.add_argument("--experiment", choices=("normal", "golem"), default=None,
                        help="Experiment mode: fixed-question interview in this condition (turns on --gui and --interaction)")
    parser.add_argument("--rounds", type=int, default=None, help="Answers per question in --experiment (default 3)")
    args = parser.parse_args()
    if args.participant and not args.log_db and not args.experiment:
        parser.error("--participant needs --log-db")
    if args.experiment:
        for flag, value in (("--scenario", args.scenario), ("--prompt", args.prompt),
                            ("--golem-face", args.golem_face), ("--no-vision", args.no_vision)):
            if value:
                parser.error(f"{flag} cannot be used with --experiment (both conditions are fixed)")
        # No console question in the experiment: the ID is given on the command line.
        if not args.log_db:
            parser.error("--experiment needs --log-db, e.g. --log-db study.db")
        if not args.participant:
            parser.error("--experiment needs --participant, e.g. --participant P01")
        from experiment import script
        args.rounds = script.ROUNDS if args.rounds is None else args.rounds
        from experiment.interview import validate_questions
        try:
            validate_questions(script.QUESTIONS, args.rounds)   # before connecting to the robot
        except ValueError as e:
            parser.error(str(e))
        args.gui = args.interaction = True
    elif args.rounds is not None:
        parser.error("--rounds is only for --experiment")
    if args.interaction and not args.gui:
        parser.error("--interaction requires --gui")
    if args.interaction and args.no_vision:
        parser.error("--interaction needs the camera and user tracking; remove --no-vision")
    if args.interaction and not 0 < args.enter_distance < args.exit_distance:
        parser.error("--enter-distance must be positive and smaller than --exit-distance")
    if args.experiment:
        from experiment.app import run_experiment
        asyncio.run(run_experiment(args))
    else:
        asyncio.run(main(args))
