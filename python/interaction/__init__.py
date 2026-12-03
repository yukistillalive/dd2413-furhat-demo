"""根据距离驱动的交互：决定魔像什么时候沉睡、召唤、苏醒。Distance-driven interaction: decides when the Golem sleeps, summons or wakes."""
from .controller import (
    AWAKE, DORMANT, RESTING, SUMMONING,
    InteractionConfig, InteractionController,
)
