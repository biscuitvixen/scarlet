"""Finds concrete times in chat messages.

Deterministic only. A cheap regex gate decides whether a message contains
an explicit time of day at all, then dateparser resolves the phrases in
the author's timezone. Bare dates ("friday") are ignored by default: a
timestamp without an hour does not help anyone coordinate, and requiring
a clock time kills most false positives (prices, scores, "may", "sat").
A caller acting on a direct request can ask for them, since someone who
typed "20 april" into a command wants that date and nothing else.

Each match also records the shape it was written in, as the Discord
timestamp style that shows the same information and no more: a bare
clock reading is a short time, a weekday with a time is the long date
and time, and so on. The author's wording is the only thing that decides
it, the resolved datetime plays no part.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta, timezone, tzinfo
from enum import StrEnum
from typing import NamedTuple
from zoneinfo import ZoneInfo

import dateparser
from dateparser.search import search_dates

# Everything here logs at DEBUG. Dropping a phrase is the normal outcome,
# not a fault, so it must not fill the log at the default level, but when
# she has gone quiet and nobody knows why this is the trail that says which
# step let the message go. Raise LOG_LEVEL to DEBUG to see it.
log = logging.getLogger(__name__)


class Shape(StrEnum):
    """How a phrase was written, named by the Discord timestamp style that
    renders the same parts of it. The value is the style letter itself,
    https://discord.com/developers/docs/reference#message-formatting-timestamp-styles
    """

    RELATIVE = "R"  # in 45 minutes
    TIME = "t"  # 8pm, 21:00
    LONG_TIME = "T"  # 21:00:30
    DATE = "d"  # 20/04
    LONG_DATE = "D"  # 20 april, friday
    DATE_TIME = "f"  # 20 april at 9pm
    LONG_DATE_TIME = "F"  # friday at 7pm


class TimeMatch(NamedTuple):
    phrase: str
    when: datetime  # timezone aware
    # the zone the author typed, when the phrase does not name it itself.
    # Callers should say it out loud: a bare "21:00" read in someone else's
    # stated CET is a guess, and a guess should be visible
    zone: str | None = None
    shape: Shape = Shape.TIME


class StatedZone(NamedTuple):
    label: str  # as typed, "CET" or "UTC+2"
    tz: tzinfo


TIME_OF_DAY = re.compile(
    r"""
      # 1 to 12 only: am and pm name a clock face that has no 13 or 0, and
      # this doubles as the listener's gate, so matching "20pm" costs
      # someone a prompt to set a timezone for a phrase that was not a time
      # seconds are optional on both clock forms, as "21:00:30" is the one
      # way to ask for the long time style
      \b(?:1[0-2]|0?[1-9])(?::[0-5]\d(?::[0-5]\d)?)?\s*(?:am|pm)\b   # 7pm, 7:30 pm
    | \b(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\b              # 19:30
    | \bat\s+(?:[01]\d|2[0-3])[0-5]\d\b           # at 1900
    | \b(?:[01]\d|2[0-3])[0-5]\d\s*(?:hrs?|hours)\b   # 1900hrs
    | \b(?:noon|midday|midnight)\b
    | \bin\s+\d+\s*(?:minutes?|mins?|hours?|hrs?)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

# a clock reading with seconds on it, the one wording that asks for the
# long time style
WITH_SECONDS = re.compile(r"\b\d{1,2}:[0-5]\d:[0-5]\d(?!\d)")

# The ways a phrase names a day without a clock reading, kept only when a
# caller asks for bare dates. Each is a word dateparser reads as a date and
# people actually type; a bare number is not here, "20" is just a number.
# The short weekday forms are in because "sat 8pm" is how people write it,
# at the cost of "I sat down" being read as saturday when dates are asked
# for, which only ever happens inside a command
WEEKDAY = re.compile(
    r"\b(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|nesday|rsday|urday)?\b",
    re.IGNORECASE,
)
MONTH_WORD = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b",
    re.IGNORECASE,
)
DAY_WORD = re.compile(r"\b(?:today|tonight|tomorrow)\b", re.IGNORECASE)
# 20/04, 20/4/2027, 20-04-27. Read day first, see DATE_ORDER below. The
# dotted form is left out, dateparser's search does not locate it
NUMERIC_DATE = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b")

# A time the author has marked for conversion by putting "!" directly in
# front of it: "!8pm", "!21:30", "!noon". The same forms as TIME_OF_DAY,
# so anything she can read can be marked; a space after the "!" is not a
# marker, that is just an exclamation
MARKED_TIME = re.compile(
    r"!(?:" + TIME_OF_DAY.pattern + r")", re.IGNORECASE | re.VERBOSE
)

# Compact 24h time ("1900") is only trusted with context ("at 1900",
# "1900hrs"), a bare 4-digit number is usually a year or just a number.
# dateparser reads "1900" as a year too, so rewrite to 19:00 before parsing.
COMPACT_24H_AT = re.compile(r"\b(at\s+)([01]\d|2[0-3])([0-5]\d)\b", re.IGNORECASE)
COMPACT_24H_HRS = re.compile(
    r"\b([01]\d|2[0-3])([0-5]\d)\s*(?:hrs?|hours)\b", re.IGNORECASE
)

# "in 45 minutes" is just now + delta, no parser needed. Handled here and
# blanked out of the text because dateparser's relative and absolute parsers
# want RELATIVE_BASE in different timezones (see extract_times), so no single
# call gets both right.
RELATIVE_IN = re.compile(
    r"\bin\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", re.IGNORECASE
)

# Timezones people actually type next to a time in chat, mapped to an IANA
# zone rather than the offset the abbreviation literally names. Someone
# writing "22:00 CET" in July means 22:00 on a Paris wall clock, even though
# CET is strictly UTC+1 and Paris is on CEST by then. dateparser reads the
# abbreviation literally and lands an hour early, which is worse than saying
# nothing at all. UTC and GMT are the exception, they mean the offset.
#
# Deliberately missing: IST (India, Israel and Ireland all claim it) and
# anything else where guessing wrong is likely. CST is read as Chicago,
# which is the common usage here but not China Standard Time.
ZONE_ALIASES = {
    "UTC": "UTC",
    "GMT": "UTC",
    "BST": "Europe/London",
    "CET": "Europe/Paris",
    "CEST": "Europe/Paris",
    "WET": "Europe/Lisbon",
    "WEST": "Europe/Lisbon",
    "EET": "Europe/Athens",
    "EEST": "Europe/Athens",
    "MSK": "Europe/Moscow",
    "ET": "America/New_York",
    "EST": "America/New_York",
    "EDT": "America/New_York",
    "CT": "America/Chicago",
    "CST": "America/Chicago",
    "CDT": "America/Chicago",
    "MT": "America/Denver",
    "MST": "America/Denver",
    "MDT": "America/Denver",
    "PT": "America/Los_Angeles",
    "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "AEST": "Australia/Sydney",
    "AEDT": "Australia/Sydney",
    "JST": "Asia/Tokyo",
    "KST": "Asia/Seoul",
    "NZST": "Pacific/Auckland",
    "NZDT": "Pacific/Auckland",
}

# Three letters and up are distinctive enough to read in any case ("8pm est").
# The two letter ones are ordinary words elsewhere, and "19:00 et 20:00" is
# French for "19:00 and 20:00", so those only count shouted.
_LONG = sorted((z for z in ZONE_ALIASES if len(z) > 2), key=len, reverse=True)
_SHORT = sorted(z for z in ZONE_ALIASES if len(z) == 2)
ZONE_NAME = re.compile(
    r"\b(?:(?i:" + "|".join(_LONG) + r")|" + "|".join(_SHORT) + r")\b"
)
# "19:00 UTC+2", "8pm GMT-5", "14:00 UTC+05:30"
ZONE_OFFSET = re.compile(r"\b(?:UTC|GMT)\s*([+-])\s*([01]?\d)(?::?([0-5]\d))?\b")

# how far from a time a zone name may sit and still be describing it, enough
# for "22:00 CET" and "22:00 (CET)" but not a stray "PT" later in a sentence
ZONE_NEAR = 4

MAX_MATCHES = 3

# dateparser's search_dates runs a phrase on into the next word when that
# word could start another date expression, so "11 am and he's" comes back
# as "11 am and". The datetime is right, only the quoted text is off, so
# these are cut from the ends before the phrase is shown to anyone
PHRASE_JUNK_TAIL = re.compile(r"(?:\s+(?:and|or|then|but|so|nd))+$", re.IGNORECASE)
# "hop on at 8pm" comes back as "on at 8pm", the "on" belonging to "hop on"
PHRASE_JUNK_HEAD = re.compile(r"^on\s+(?=at\b)", re.IGNORECASE)

# anything closer than this is happening "now-ish" for everyone in the
# conversation, converting it just adds noise
MIN_LEAD = timedelta(hours=1)


def _trim_phrase(phrase: str) -> str:
    """Cut the words dateparser tacked on that are not part of the time."""
    trimmed = PHRASE_JUNK_HEAD.sub("", PHRASE_JUNK_TAIL.sub("", phrase.strip()))
    if trimmed != phrase.strip():
        log.debug("trimmed %r to %r", phrase, trimmed)
    return trimmed


def _brief(pairs) -> str:
    """Render (phrase, datetime) pairs short enough to read in a log line.

    A raw list of datetimes carries its tzinfo repr with it and wraps three
    times in a terminal, which is no use when you are scanning for the one
    line that explains the silence.
    """
    return ", ".join(f"{p!r} -> {w:%Y-%m-%d %H:%M %Z}" for p, w in pairs) or "nothing"


def _names_a_date(phrase: str) -> bool:
    """Whether a phrase with no clock reading in it still names a day."""
    return any(p.search(phrase) for p in (WEEKDAY, MONTH_WORD, DAY_WORD, NUMERIC_DATE))


def _shape(phrase: str, timed: bool, dated: bool) -> Shape:
    """The style that shows what the author wrote and nothing more.

    timed says the phrase has a clock reading, dated that it carries a
    date beyond that. Long forms are chosen by the one thing they add:
    seconds for the long time, a weekday for the long date and time, and
    a worded rather than numeric date for the long date.
    """
    if not timed:
        worded = WEEKDAY.search(phrase) or MONTH_WORD.search(phrase)
        return Shape.LONG_DATE if worded or DAY_WORD.search(phrase) else Shape.DATE
    if dated:
        return Shape.LONG_DATE_TIME if WEEKDAY.search(phrase) else Shape.DATE_TIME
    return Shape.LONG_TIME if WITH_SECONDS.search(phrase) else Shape.TIME


def _carries_a_date(phrase: str) -> bool:
    """Say whether a phrase dates itself, beyond naming a time of day.

    Cut the time out of "friday at 7pm" and dateparser still finds a date in
    what is left; cut it out of "at 7pm" and there is nothing there. Asking
    the parser is better than keeping our own list of the words it knows.
    """
    residue = TIME_OF_DAY.sub(" ", phrase)
    if not residue.strip():
        return False
    return bool(
        search_dates(residue, languages=["en"], settings={"DEFAULT_LANGUAGES": ["en"]})
    )


def _next_occurrence(when: datetime, now: datetime, tz: tzinfo) -> datetime:
    """Put a bare time of day on the next day its clock reading comes round.

    A phrase that names no date has to borrow one, and dateparser borrows it
    from RELATIVE_BASE badly: it moves a time that has already passed to
    tomorrow, then pins the month back to the base's month, so on the last
    day of a month the answer lands weeks in the past (31 July 20:34, "20:00"
    -> 1 July) and on new year's eve it keeps the rolled year but not the
    rolled month (31 Dec -> 1 Dec of the following year). Both are silently
    dropped as past times, which is the whole feature going quiet for a day
    a month. "The next time that clock reads so" is all a bare time means,
    so work it out here rather than leaning on the parser for it.
    """
    # wall clock arithmetic, not elapsed time: a day later across a DST
    # change is the same reading on the clock, an hour off in real seconds
    local = now.replace(tzinfo=None)
    stamp = local.replace(
        hour=when.hour, minute=when.minute, second=when.second, microsecond=0
    )
    if stamp < local:
        stamp += timedelta(days=1)
    placed = stamp.replace(tzinfo=tz)
    if placed.date() != when.date():
        # the parser and this function disagreeing about the day is the
        # month-end fault above, so say when the workaround earns its keep
        log.debug("placed bare time on %s, dateparser said %s", placed, when)
    return placed


def marked_only(text: str) -> str | None:
    """text with only its marked times left readable, or None if none are.

    Unmarked times are blanked to spaces of the same length, so the
    author's "we were up until 3am, !8pm tonight" converts just the 8pm,
    and the "!" is dropped from the marked ones so the quoted phrase
    reads as the time itself.
    """
    marked = {(m.start() + 1, m.end()) for m in MARKED_TIME.finditer(text)}
    if not marked:
        return None
    text = TIME_OF_DAY.sub(
        lambda m: m.group(0) if m.span() in marked else " " * len(m.group(0)), text
    )
    return MARKED_TIME.sub(lambda m: m.group(0)[1:], text)


def explicit_zone(text: str) -> StatedZone | None:
    """Return the timezone a message states for its own times, if any.

    A message carrying its own zone ("22:00 CET") is readable by everyone
    without knowing who wrote it, so the caller can convert it whether or
    not the author has registered a timezone. Only a zone sitting next to a
    time counts, so "the 19:00 PT stream" resolves but "I ride the CET line"
    does not.
    """
    spans = [m.span() for m in TIME_OF_DAY.finditer(text)]
    if not spans:
        return None

    def beside_a_time(start: int, end: int) -> bool:
        return any(
            start - t_end <= ZONE_NEAR and t_start - end <= ZONE_NEAR
            for t_start, t_end in spans
        )

    # offsets first, "UTC+2" would otherwise match the bare "UTC" alias
    for m in ZONE_OFFSET.finditer(text):
        if beside_a_time(*m.span()):
            sign, hours, minutes = m.groups()
            delta = timedelta(hours=int(hours), minutes=int(minutes or 0))
            return StatedZone(m.group(0), timezone(-delta if sign == "-" else delta))

    for m in ZONE_NAME.finditer(text):
        if beside_a_time(*m.span()):
            return StatedZone(m.group(0), ZoneInfo(ZONE_ALIASES[m.group(0).upper()]))
    return None


def extract_times(
    text: str,
    tz: tzinfo | None,
    now: datetime | None = None,
    *,
    min_lead: timedelta = MIN_LEAD,
    max_matches: int = MAX_MATCHES,
    dates_alone: bool = False,
) -> list[TimeMatch]:
    """Return up to max_matches concrete times found in text.

    tz is the zone the author's bare times are read in, and may be None
    when their timezone is unknown: a message that states its own zone
    still resolves, anything else comes back empty.

    Times less than min_lead ahead of now are dropped, close enough that
    a conversion helps nobody. Both limits exist because reading along in
    a channel is unsolicited; someone who asked outright should pass a
    zero min_lead, they know what they want converted.

    now anchors relative phrases ("in 45 minutes") and future preference,
    mainly so tests can pin it. Defaults to the current time.

    dates_alone keeps phrases that name a day but no clock reading
    ("friday", "20 april"), placed at midnight in the author's zone. Off
    by default because in open chat a bare weekday is a false positive
    far more often than a plan; a command that was handed the phrase
    should turn it on.
    """
    if "<t:" in text:
        log.debug("already has a timestamp, leaving it alone: %r", text)
        return []
    if not TIME_OF_DAY.search(text) and not (dates_alone and _names_a_date(text)):
        log.debug("no time of day in %r", text)
        return []
    # a zone the author spelled out beats the one they registered, that is
    # the whole point of typing it
    stated = explicit_zone(text)
    tz = stated.tz if stated else tz
    if tz is None:
        log.debug("no zone stated and none registered, cannot place %r", text)
        return []
    log.debug(
        "reading %r in %s%s",
        text,
        tz,
        f", zone stated as {stated.label!r}" if stated else "",
    )

    text = COMPACT_24H_AT.sub(r"\g<1>\g<2>:\g<3>", text)
    text = COMPACT_24H_HRS.sub(r"\g<1>:\g<2>", text)

    spoken = text  # what the author wrote, before anything is blanked out
    zone_spans: list[tuple[int, int]] = []
    if stated is not None:
        # blank the zone so dateparser doesn't apply the abbreviation's
        # literal offset on top of the zone it already resolved to. Blanking
        # keeps the length, so these spans stay valid against spoken and the
        # token can be put back on the phrase we report
        def blank_zone(m: re.Match) -> str:
            zone_spans.append(m.span())
            return " " * len(m.group(0))

        text = ZONE_OFFSET.sub(blank_zone, text)
        text = ZONE_NAME.sub(blank_zone, text)

    def restate(phrase: str, start: int) -> tuple[str, str | None]:
        """Give a phrase its zone back, either inline or as a label.

        Returns the phrase to quote and, when the zone is not part of it,
        the zone to name alongside. One or the other always says where the
        time came from, never neither.
        """
        if stated is None:
            return phrase, None
        end = start + len(phrase)
        for zone_start, zone_end in zone_spans:
            if start < 0:
                break
            if start - zone_end <= ZONE_NEAR and zone_start - end <= ZONE_NEAR:
                # the author wrote the zone against this time, quote them
                lo, hi = min(start, zone_start), max(end, zone_end)
                said = spoken[lo:hi]
                # blanking the zone out of "22:00 (CET)" leaves the closing
                # bracket outside the span, and a lone "(" reads as a typo
                for opener, closer in ("()", "[]"):
                    if said.count(opener) > said.count(closer) and (
                        spoken[hi : hi + 1] == closer
                    ):
                        said += closer
                return said.strip(), None
        # a bare time borrowing the zone stated elsewhere in the message,
        # or a phrase we could not place, which gets the label to be safe
        return phrase, stated.label

    if now is None:
        now = datetime.now(tz)
    now = now.astimezone(tz)

    matches: list[TimeMatch] = []
    seen: set[int] = set()

    def relative(m: re.Match) -> str:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        delta = (
            timedelta(hours=amount)
            if unit.startswith("h")
            else timedelta(minutes=amount)
        )
        when = now + delta
        unix = int(when.timestamp())
        if delta >= min_lead and unix not in seen and len(matches) < max_matches:
            seen.add(unix)
            matches.append(TimeMatch(m.group(0), when, shape=Shape.RELATIVE))
        else:
            log.debug("dropped relative %r, %s away", m.group(0), delta)
        # blank the span so dateparser doesn't parse it again
        return " " * len(m.group(0))

    text = RELATIVE_IN.sub(relative, text)

    if TIME_OF_DAY.search(text) or dates_alone:
        # dateparser's future preference for bare times compares the parsed
        # time converted to UTC against RELATIVE_BASE, so the base must be
        # naive UTC (its own default), not wall-clock in the target zone
        base = now.astimezone(timezone.utc).replace(tzinfo=None)
        settings = {
            "PREFER_DATES_FROM": "future",
            "RETURN_AS_TIMEZONE_AWARE": True,
            "TIMEZONE": str(tz),
            "RELATIVE_BASE": base,
            # 20/04 is the twentieth of April, as everyone here writes it
            "DATE_ORDER": "DMY",
            # search_dates runs full-text language detection first and
            # drops the message outright if it can't name a language.
            # A message that is only a time ("7pm", "21:00?") has no
            # detectable language, and the languages= list above is only
            # consulted as a fallback when it holds more than one entry,
            # so those never reached the parser at all. This is the
            # documented way to say "assume English when unsure".
            "DEFAULT_LANGUAGES": ["en"],
        }
        found = search_dates(text, languages=["en"], settings=settings)
    else:
        settings = {}
        found = None
    # the parser's raw answer, before any of our filtering. This is the line
    # that says whether she went quiet because nothing was said or because
    # dateparser read what was said wrongly
    log.debug("dateparser read %r as %s", text, _brief(found or []))

    # search_dates returns substrings in the order they appear, so walking a
    # cursor along the text locates each one well enough to find its zone
    cursor = 0
    for phrase, when in found or []:
        if len(matches) == max_matches:
            log.debug("hit the %d match cap, ignoring the rest", max_matches)
            break
        phrase = _trim_phrase(phrase)
        # search_dates only locates the phrase. Its value comes from the
        # plain parser, which reads the trimmed phrase on its own: the
        # search path reads a spaced "11 am" as the first of November, and
        # a trailing conjunction can push a time to midnight
        reread = dateparser.parse(phrase, languages=["en"], settings=settings)
        if reread is None:
            log.debug("dropped %r, does not parse on its own", phrase)
            continue
        if reread != when:
            log.debug("reread %r as %s, search had %s", phrase, reread, when)
        when = reread
        start = text.find(phrase, cursor)
        if start >= 0:
            cursor = start + len(phrase)
        # search_dates happily matches bare numbers and weekdays, so a
        # phrase without a clock reading is kept only when bare dates were
        # asked for and it names a day in words or digits
        timed = bool(TIME_OF_DAY.search(phrase))
        if not timed and not (dates_alone and _names_a_date(phrase)):
            log.debug("dropped %r, no time of day in it", phrase)
            continue
        when = when.astimezone(tz)
        dated = timed and _carries_a_date(phrase)
        shape = _shape(phrase, timed, dated)
        if not timed:
            # dateparser puts "tomorrow" at the current wall time; a day
            # with no time named starts at midnight
            when = datetime.combine(when.date(), time(), tzinfo=tz)
        elif not dated:
            when = _next_occurrence(when, now, tz)
        # a bare date is in the past only once the whole day is, midnight
        # this morning is still "today"
        if not timed and when.date() < now.date():
            log.debug("dropped %r, %s has already passed", phrase, when.date())
            continue
        if timed and when - now < min_lead:
            log.debug(
                "dropped %r, %s is only %s from now, under the %s lead",
                phrase,
                when,
                when - now,
                min_lead,
            )
            continue
        unix = int(when.timestamp())
        if unix in seen:
            log.debug("dropped %r, %s already matched", phrase, when)
            continue
        seen.add(unix)
        said, zone = restate(phrase, start)
        matches.append(TimeMatch(said, when, zone, shape))
    log.debug("kept %s", _brief((m.phrase, m.when) for m in matches))
    return matches
