"""Preview a condition's LED on the robot, to tune colour and blue_scale.

From the python/ folder:
    python -m experiment.led_preview --condition golem
    python -m experiment.led_preview --condition normal --blue-scale 0.8
    python -m experiment.led_preview --condition golem --color "#A050FF" --blue-scale 0.6 --seconds 60

Shows the dim sleep light for a few seconds, then the breathing pattern until --seconds
have passed or Ctrl+C. Without --color / --blue-scale it uses the values in script.py.
When you like a combination, copy it into LED_COLOR / LED_BLUE_SCALE in script.py.
"""
import argparse
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from furhat_realtime_api import AsyncFurhatClient

from scenario.scenario_module import breathing_led

from . import script
from .conditions import dim_led

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=True)


async def preview(host: str, auth_key: str | None, color: str, blue_scale: float, seconds: float,
                  dormant_s: float):
    frames = breathing_led(color, blue_scale=blue_scale)
    dim = dim_led(color, blue_scale)
    peak = max(frames, key=lambda f: sum(int(f[0][i:i + 2], 16) for i in (1, 3, 5)))[0]
    print(f"colour {color}  blue_scale {blue_scale}  ->  breathing peak {peak}, floor {frames[0][0]},"
          f" sleep light {dim}")
    furhat = AsyncFurhatClient(host, auth_key=auth_key)
    await furhat.connect()
    try:
        print(f"sleep light for {dormant_s:.0f} s ...")
        await furhat.request_led_set(dim)
        await asyncio.sleep(dormant_s)
        print(f"breathing for {seconds:.0f} s (Ctrl+C to stop) ...")
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        index = 0
        while loop.time() < end:
            frame, hold = frames[index % len(frames)]
            await furhat.request_led_set(frame)
            await asyncio.sleep(hold)
            index += 1
    finally:
        try:
            await furhat.request_led_set("#000000")
        finally:
            await furhat.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--condition", choices=script.CONDITIONS, required=True)
    parser.add_argument("--color", default=None, help="#RRGGBB, default LED_COLOR[condition] in script.py")
    parser.add_argument("--blue-scale", type=float, default=None,
                        help="blue factor 0..1, default LED_BLUE_SCALE[condition] in script.py")
    parser.add_argument("--seconds", type=float, default=30.0, help="how long to breathe")
    parser.add_argument("--dormant-seconds", type=float, default=4.0, help="how long to show the sleep light first")
    parser.add_argument("--host", default=os.environ.get("FURHAT_HOST", "127.0.0.1"))
    parser.add_argument("--auth_key", default=os.environ.get("FURHAT_AUTH_KEY") or None)
    args = parser.parse_args()
    color = args.color or script.LED_COLOR[args.condition]
    blue = script.LED_BLUE_SCALE[args.condition] if args.blue_scale is None else args.blue_scale
    if not (len(color) == 7 and color.startswith("#")):
        parser.error("--color must look like #RRGGBB")
    try:
        asyncio.run(preview(args.host, args.auth_key, color, blue, args.seconds, args.dormant_seconds))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
