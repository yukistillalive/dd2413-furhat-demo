"""Everything the robot says or uses in the experiment, in one place.

Edit this file to change the interview. The two conditions differ ONLY in:
  INTRO (first sentence), whether the summoning ritual runs (SUMMON), and LED.
Everything else below is shared by both conditions.
"""

CONDITIONS = ("normal", "golem")

# ---- 1. Introduction: two fixed sentences, spoken as is (no Gemini) ----

_INTRO_SECOND = ("You can share as much or as little as you feel comfortable with, "
                 "and you can skip any question. There are no right or wrong answers.")
INTRO = {
    "normal": (
        "Hello. I'm a companion robot here listening to you. "
        "Let's talk about your recent life and feelings.",
        _INTRO_SECOND,
    ),
    "golem": (
        "Hello. I'm a mythical artificial being here listening to you. "
        "Tell me anything about your recent life and feelings.",
        _INTRO_SECOND,
    ),
}

# ---- 2. Summoning ritual (golem only): DORMANT -> SUMMONING lines in interaction/controller.py ----

SUMMON = {"normal": False, "golem": True}
# Seconds after person_left before the robot gives up and sleeps (lab demo: 5 s). Long, because
# the robot's tracking drops people for a moment; anyone back within it is the same participant
# (no sleep, no repeated introduction).
LEAVE_GRACE_S = 15.0
# Golem only. Line 1 is said once the participant has stood 1.5 s in the far zone; line 2
# 10 s later if they are still in the far zone. No first person ("I") and no "Golem".
SUMMON_LINES = (
    "Traveller... come closer.",
    "Step nearer... and be heard.",
)

# ---- 3. LED: breathing colour per condition ----
# blue_scale: the ring's blue is much stronger than a screen's, so blue is multiplied by
# this factor (the lab golem's gold uses 0.35). White and purple need more blue than a warm
# tint. These are first guesses: check on the robot with
#   python -m experiment.led_preview --condition normal
#   python -m experiment.led_preview --condition golem --color "#A040FF" --blue-scale 0.5
LED_COLOR = {"normal": "#FFFFFF", "golem": "#B040FF"}
LED_BLUE_SCALE = {"normal": 0.6, "golem": 0.6}
# Sleep light (DORMANT, SUMMONING, after the interview): the same colour, dimmed so its
# brightest channel is this value (the lab golem's ember #140802 has 0x14 = 20).
DORMANT_LED_MAX = 20

# ---- Interview (identical for both conditions) ----

QUESTIONS = (
    ("Q1", "What's something you did recently that you remember particularly well? "
           "Could you briefly describe what happened?"),
    ("Q2", "What do you usually do in your spare time? Why?"),
    ("Q3", "Is there something you've been feeling worried or uncertain about recently? "
           "If you feel comfortable sharing, how has it affected you?"),
)
# Answers per question: after each answer but the last, Gemini reflects and asks one
# follow-up; after the last one it only thanks the participant. --rounds overrides this.
ROUNDS = 3

CLOSING = "Thank you for sharing your thoughts. This concludes our conversation."
WELCOME_BACK = "Welcome back. Let's continue."   # participant left mid-interview and came back
SKIP_LINE = "That's completely fine. Let's move on."
SILENCE_PROMPT = "Take your time. If you'd rather not answer, you can just say skip."
FILLER_LINE = "Hmm..."                           # Gemini slower than FILLER_DELAY_S
FILLER_DELAY_S = 3.0
# Gemini failed, timed out or returned nothing usable:
FALLBACK_FOLLOWUP = "Could you tell me a little more about that?"   # after answers 1..rounds-1
FALLBACK_THANKS = "Thank you for sharing that."                     # after the last answer
CONCERN_FALLBACK = "Thank you for telling me. I'm sorry that it has been so hard."
REPLY_TIMEOUT_S = 10.0   # longer than this -> fallback line

# ---- Pace ----
# Pause between two fixed lines in a row: introduction 1 -> 2, introduction -> first question,
# Gemini's thank-you or the skip line -> next question, -> closing line.
PAUSE_BETWEEN_LINES_S = 1.0

# ---- Silence (per answer) ----
# An empty listen ends after NO_SPEECH_TIMEOUT_S, so silence is only checked every 5 s:
# SILENCE_S = 14 means the prompt comes after 3 empty listens (~15 s), and the skip after
# 3 more (~15 s after the prompt).
NO_SPEECH_TIMEOUT_S = 5.0
SILENCE_S = 14.0
# Pause that ends an answer. Longer than the lab demo (1.8 s): people pause while telling
# something personal.
END_SPEECH_TIMEOUT_S = 2.5

# ---- Skip words ----
# An answer counts as "skip" when it has at most SKIP_MAX_WORDS words and matches one of
# these regular expressions (lower case, punctuation removed, leading um/uh/so/well dropped).
# They are deliberately narrow: "I passed my exam" or "I skip breakfast" are answers.
SKIP_MAX_WORDS = 10
SKIP_PATTERNS = (
    # the whole answer is a skip/pass request: "skip", "pass", "can we skip this one please"
    r"^(let's |lets |can we |could we |can i |could i |may i |i'd like to |i would like to |"
    r"i want to |i wanna |i'll |i will |please )?(just )?(skip|pass)"
    r"( it| this| that| this one| that one| this question| the question| on this| on that| on this one)?"
    r"( please)?$",
    r"\bskip (it|this|that|this one|that one|this question|the question)\b",
    r"\bnext question( please)?$",           # "next question", "can we go to the next question"
    r"\b(i'd|id|i would) rather not\b",
    r"\b(i'd|id|i would|i) prefer not\b",
    r"\b(don't|dont|do not) (really )?want to (answer|talk about|say|share)\b",
    r"\bno comment\b",
)
# Leading words dropped before matching (so "um, skip" is a skip).
SKIP_LEADING_WORDS = ("um", "uh", "uhh", "erm", "er", "hmm", "so", "well", "okay", "ok", "oh", "actually")
# Utterances made only of these words are noise, not an answer (the robot keeps listening).
NOISE_WORDS = ("um", "uh", "uhh", "erm", "er", "hmm", "hm", "ah", "oh", "mm", "mhm")
# Words Furhat's recognizer should prefer.
LISTEN_PHRASES = ("skip", "pass", "next question", "I'd rather not say")

# ---- Gemini (identical for both conditions) ----

SYSTEM_PROMPT = (
    "You are a robot having a short, gentle interview with a participant about their "
    "recent life and feelings. Everything you say is spoken aloud, in English. "
    "Use one or two short sentences. No markdown, lists or emojis. "
    "Be warm, calm and non-judgmental. Do not give advice, do not diagnose, do not "
    "talk about yourself, and do not push the participant to say more than they want. "
    "Accept short answers. Never mention that you are following a script."
)
REPLY_FORMAT = (
    "Return one JSON object and no other text, with exactly these fields: "
    '{"say": "what you speak", "emotion": "neutral", "skip": false, "concern": false}. '
    "emotion is how your face looks while you speak and is never spoken; allowed values: "
    "{emotions}. "
    "skip is true only if the participant makes clear they do not want to answer this "
    "question; then say may be empty. "
    "concern is true only if the participant mentions serious distress, a crisis, or "
    "harming themselves or someone else; then say is one short caring sentence with no "
    "question and no advice."
)
# The turn instruction is sent with the request but never stored in the history.
TURN_FOLLOWUP = (
    'Interview question: "{question}"\n'
    'The participant\'s answer ({round} of {rounds}): "{answer}"\n'
    "In say: first briefly reflect or acknowledge what they said in one short sentence, "
    "then ask one gentle follow-up question about the same topic."
)
TURN_FINAL = (
    'Interview question: "{question}"\n'
    'The participant\'s last answer to it: "{answer}"\n'
    "In say: one short sentence thanking them for sharing. Do not ask any question."
)
