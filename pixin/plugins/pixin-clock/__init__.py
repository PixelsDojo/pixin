"""pixin-clock: today's date and time in South Africa on every turn.

Hermes calls a pre_llm_call hook before each model request; a returned {"context": "..."} is added to that turn's user message (never to the stored
system prompt, so the prompt cache is not disturbed). This plugin reads only the clock: no tools, no files, no network, nothing is written.
Standard library only."""
import datetime

SAST = datetime.timezone(datetime.timedelta(hours=2), "SAST")          # South Africa has no daylight saving
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def line(now=None):
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(SAST)
    return "Current date and time: %s %d %s %d, %02d:%02d SAST (South Africa). Use this for any date question; ignore your own sense of the date." % (
        DAYS[now.weekday()], now.day, MONTHS[now.month - 1], now.year, now.hour, now.minute)


def _before_model_call(**_kwargs):
    return {"context": line()}


def register(ctx):
    ctx.register_hook("pre_llm_call", _before_model_call)
