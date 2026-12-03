"""Build a test database with synthetic sessions, written through the real ConversationLog.

    cd python
    python -m store.make_test_db                       # -> store/testdata/test_conversations.db
    python -m store.make_test_db --out /tmp/t.db --force

All data is invented (fake participants, fake sentences). It is deterministic, so the
same command always gives the same file. Use it to try the example queries in
README.md, or to point other tools at a database with realistic content.

Sessions it contains (one program run each, like a real study):
    P01  summoned, 3 turns (one slow, with filler), silence prompt
    P02  2 turns, one Gemini error, one skipped utterance
    P03  golem -> normal mode by voice, one more turn
"""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from store import conversation_log
from store.conversation_log import ConversationLog

DEFAULT_OUT = Path(__file__).parent / "testdata" / "test_conversations.db"
START = datetime(2026, 11, 17, 10, 0, 0, tzinfo=timezone.utc)
MODEL = "gemini-fake-model"
PROMPT = "You are the Golem. (synthetic test data)"
OPENING = "I am awake... Welcome, traveller. Ask, and I shall answer."


class Timeline:
    """One fake clock for both the monotonic clock and the UTC timestamps."""

    def __init__(self):
        self.t = 0.0

    def mono(self) -> float:
        return self.t

    def wall(self) -> str:
        return (START + timedelta(seconds=self.t)).isoformat(timespec="milliseconds")

    def advance(self, seconds: float):
        self.t += seconds


async def say(log, tl, mode, user_text, robot_text, *, think_s=0.9, emotion="warm"):
    """One participant utterance followed by the robot's reply, with the measured response time."""
    await log.log_message("user", user_text, source="asr", mode=mode)
    tl.advance(think_s)
    await log.log_message("robot", robot_text, source="reply", mode=mode, emotion=emotion,
                          latency_ms=round(think_s * 1000),
                          raw_text=f'{{"say": "{robot_text}", "emotion": "{emotion}"}}')
    tl.advance(3.0)


async def session(path, tl, participant_id, script):
    """One program run for one participant."""
    log = ConversationLog(str(path), participant_id=participant_id, clock=tl.mono)
    await log.start_session(MODEL, "golem", PROMPT)
    await script(log)
    await log.end_session()
    log.close()
    tl.advance(300)   # break between participants


async def build(path: Path):
    tl = Timeline()
    conversation_log._now = tl.wall          # fake UTC timestamps (module-level helper)

    async def p01(log):
        tl.advance(30)
        await log.log_message("robot", "Traveller... come closer. The Golem stirs.", source="summon", mode="golem")
        tl.advance(10)
        await log.log_message("robot", "Do not be afraid... Step nearer, and I shall wake.", source="summon", mode="golem")
        tl.advance(4)
        await log.log_event("session", "start")
        await log.log_message("robot", "I am awake... welcome, traveller in the blue jacket. Ask, and I shall answer.",
                              source="opening", mode="golem", emotion="warm")
        tl.advance(6)
        await say(log, tl, "golem", "Who made you?", "Clay and a word, long ago.", think_s=0.8, emotion="solemn")
        await say(log, tl, "golem", "How old are you really?", "Older than your oldest story.", think_s=1.1,
                  emotion="serene")
        # a slow reply: the filler line is spoken after 3 s
        await log.log_message("user", "Can you tell me what you guard here?", source="asr", mode="golem")
        tl.advance(3.0)
        await log.log_event("filler", "Hmm... let me consider.")
        await log.log_message("robot", "Hmm... let me consider.", source="filler", mode="golem")
        tl.advance(2.5)
        await log.log_message("robot", "The door behind you, and the words behind the door.", source="reply",
                              mode="golem", emotion="thinking", latency_ms=5600,
                              raw_text='{"say": "The door behind you, and the words behind the door.", "emotion": "thinking"}')
        tl.advance(10)
        await log.log_event("silence", "prompt")
        await log.log_message("robot", "Do you have a question for me, traveller?", source="silence_prompt",
                              mode="golem")
        tl.advance(8)

    async def p02(log):
        tl.advance(5)
        await log.log_event("session", "start")
        await log.log_message("robot", OPENING, source="opening", mode="golem", emotion="warm")
        tl.advance(5)
        await say(log, tl, "golem", "Hello, are you real?", "As real as stone and patience.", think_s=0.7,
                  emotion="solemn")
        await log.log_message("user", "um yeah", source="asr", mode="golem")
        await log.log_event("skipped", "um yeah")                  # not a complete question: no Gemini call
        tl.advance(4)
        await log.log_message("user", "What do you think of people?", source="asr", mode="golem")
        await log.log_event("gemini_error", "503 UNAVAILABLE: model overloaded")
        tl.advance(2.0)
        await log.log_message("robot", "Sorry, I didn't catch that. Could you say it again?", source="reply",
                              mode="golem", emotion="neutral", latency_ms=2000)
        tl.advance(6)

    async def p03(log):
        tl.advance(5)
        await log.log_event("session", "start")
        await log.log_message("robot", OPENING, source="opening", mode="golem", emotion="warm")
        tl.advance(5)
        await log.log_message("user", "normal mode", source="asr", mode="golem")
        await log.log_event("behavior", "default")
        tl.advance(0.8)
        await log.log_message("robot", "I am back to my normal self. What shall we talk about?", source="cue",
                              mode="default", emotion="warm", latency_ms=800)
        tl.advance(4)
        await say(log, tl, "default", "Tell me a joke", "Why did the robot cross the room? To meet you.",
                  think_s=1.2, emotion="warm")

    await session(path, tl, "P01", p01)
    await session(path, tl, "P02", p02)
    await session(path, tl, "P03", p03)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"database to create (default {DEFAULT_OUT})")
    parser.add_argument("--force", action="store_true", help="overwrite the file if it already exists")
    args = parser.parse_args()
    if args.out.exists():
        if not args.force:
            parser.error(f"{args.out} already exists; use --force to replace it")
        for suffix in ("", "-wal", "-shm"):
            Path(str(args.out) + suffix).unlink(missing_ok=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(build(args.out))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
