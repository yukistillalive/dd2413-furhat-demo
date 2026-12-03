"""The two experiment conditions as Scenario + InteractionConfig.

Both conditions share the voice (the robot's startup voice), the face, the
expressions, the system prompt and the whole interview. They differ only in
the scenario name, the LED colour (breathing + dim sleep light) and whether
the summoning ritual runs. test_experiment.py checks that.
"""
from gui.expressions import LABELS as EMOTION_LABELS
from interaction.controller import InteractionConfig
from scenario import Scenario, ScenarioManager
from scenario.scenario_module import breathing_led, led_color

from . import script


def make_scenario(condition: str) -> Scenario:
    _check(condition)
    return Scenario(
        name=condition,
        system_instruction=script.SYSTEM_PROMPT,
        # Not used: the interview speaks fixed lines instead of Gemini openings.
        opening_prompt="(experiment: fixed introduction)",
        enter_prompt="(experiment: no behavior switch)",
        gemini_voice="",          # parked Gemini Live path only
        reverb_mix=0.0,
        face_id=None,             # keep the startup face
        led_frames=breathing_led(script.LED_COLOR[condition],
                                 blue_scale=script.LED_BLUE_SCALE[condition]),
        furhat_gender=None,       # keep the robot's startup voice (no golem male voice)
        microexpressions=True,
        head_sway=False,
    )


def dim_led(color: str, blue_scale: float) -> str:
    """The same hue as the breathing light, dimmed so its brightest channel is DORMANT_LED_MAX."""
    peak = led_color(color, 1.0, blue_scale)
    brightest = max(int(peak[i:i + 2], 16) for i in (1, 3, 5)) or 1
    return led_color(color, script.DORMANT_LED_MAX / brightest, blue_scale)


def dormant_led(condition: str) -> str:
    """Sleep light: a dim version of the condition's breathing colour."""
    _check(condition)
    return dim_led(script.LED_COLOR[condition], script.LED_BLUE_SCALE[condition])


def interaction_config(condition: str) -> InteractionConfig:
    _check(condition)
    return InteractionConfig(
        summon=script.SUMMON[condition],
        same_visitor_s=script.LEAVE_GRACE_S,   # tracking drops people briefly (lab: 5 s)
        summon_lines=script.SUMMON_LINES,   # only spoken where summon is True (golem)
        opening_cue=None,          # no clothing line; the interview speaks the introduction
        rewake_after_rest=False,   # after the closing line only `next <ID>` wakes the robot
        dormant_led=dormant_led(condition),
    )


class ExperimentScenarioManager(ScenarioManager):
    """ScenarioManager with the interview reply format. No behavior switching, no camera."""

    def __init__(self, condition: str):
        super().__init__(make_scenario(condition))
        self.condition = condition
        self.use_vision = False

    def instruction_text(self) -> str:
        return (self.scenario.system_instruction.strip() + "\n\n"
                + script.REPLY_FORMAT.replace("{emotions}", ", ".join(EMOTION_LABELS)))

    async def switch(self, name: str) -> bool:
        raise RuntimeError("Behavior switching is off in the experiment")


def _check(condition: str):
    if condition not in script.CONDITIONS:
        raise ValueError(f"Unknown condition {condition!r}; use one of {script.CONDITIONS}")
