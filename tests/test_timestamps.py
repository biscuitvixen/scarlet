import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import discord
import pytest

from scarlet.cogs.timestamps import (
    ASKED_MIN_LEAD,
    CONVERT_MENU,
    PERSONAL,
    TIMESTAMP_STYLES,
    Timestamps,
    _render,
    _render_codes,
    is_nudge,
)
from scarlet.timeparse import Shape, TimeMatch

LONDON = ZoneInfo("Europe/London")
WHEN = datetime(2026, 7, 1, 19, 0, tzinfo=LONDON)
UNIX = int(WHEN.timestamp())


BOT_ID = 999


def make_cog(tz_name=None):
    bot = Mock()
    bot.user = Mock()
    bot.user.id = BOT_ID
    bot.db = Mock()
    bot.db.get_timezone = AsyncMock(return_value=tz_name)
    return Timestamps(bot)


def make_message(content, author_id=1, is_bot=False, message_id=0, mentions=()):
    message = Mock()
    message.id = message_id
    message.content = content
    message.author.id = author_id
    message.author.bot = is_bot
    message.mentions = list(mentions)
    message.reference = None
    message.reply = AsyncMock()
    return message


def make_channel(history):
    """A channel whose history() yields the given messages, newest first."""

    async def _history(**kwargs):
        for message in history:
            yield message

    channel = Mock()
    channel.id = 42
    channel.history = _history
    return channel


def bot_reply_to(message_id):
    reply = make_message("converted", author_id=BOT_ID, is_bot=True)
    reply.reference = Mock()
    reply.reference.message_id = message_id
    return reply


def run(coro):
    return asyncio.run(coro)


def reply_text(message):
    return message.reply.call_args.args[0]


def test_bot_messages_are_ignored():
    cog = make_cog(tz_name=None)
    msg = make_message("meet at 7pm", is_bot=True)
    run(cog.on_message(msg))
    msg.reply.assert_not_called()
    cog.bot.db.get_timezone.assert_not_called()


def test_message_without_a_time_is_ignored():
    cog = make_cog(tz_name=None)
    msg = make_message("see you friday")
    run(cog.on_message(msg))
    msg.reply.assert_not_called()
    cog.bot.db.get_timezone.assert_not_called()


def test_preformatted_timestamp_is_ignored():
    cog = make_cog(tz_name=None)
    msg = make_message("meet at <t:1751652000:F> please")
    run(cog.on_message(msg))
    msg.reply.assert_not_called()


def test_a_plain_message_with_a_time_in_it_gets_no_reply():
    # the users asked for this: she converts only when called
    cog = make_cog(tz_name="Europe/London")
    msg = make_message("dinner at 7pm tomorrow")
    run(cog.on_message(msg))
    msg.reply.assert_not_called()
    cog.bot.db.get_timezone.assert_not_called()


def test_render_plain_match():
    line = _render([TimeMatch("21:00", WHEN)])
    assert line == f'"21:00" is <t:{UNIX}:F> (<t:{UNIX}:R>)'


def test_render_names_a_borrowed_zone():
    line = _render([TimeMatch("21:00", WHEN, "CET")])
    assert line == f'"21:00" in CET is <t:{UNIX}:F> (<t:{UNIX}:R>)'


def test_render_one_line_per_match():
    lines = _render([TimeMatch("20:00", WHEN), TimeMatch("21:00", WHEN)])
    assert len(lines.splitlines()) == 2


def test_asked_min_lead_is_off():
    # /time was asked directly, nothing it finds is too soon to convert
    assert ASKED_MIN_LEAD.total_seconds() == 0


# with no style chosen the markup shows what was typed and no more, so
# the letter comes from the shape the parser read each phrase in
@pytest.mark.parametrize("shape", list(Shape))
def test_codes_default_to_the_shape_of_each_match(shape):
    text = _render_codes([TimeMatch("7pm", WHEN, shape=shape)], None)
    assert text.startswith(f"```\n<t:{UNIX}:{shape.value}>\n```\n"), (
        f"code block should carry style {shape.value} alone, got: {text!r}"
    )
    assert f'"7pm" shows as <t:{UNIX}:{shape.value}>' in text, (
        f"preview line missing or wrong, got: {text!r}"
    )


def test_codes_pick_a_style_per_match_not_per_reply():
    # two phrases of different shape in one request each keep their own
    date = TimeMatch("friday at 7pm", WHEN, shape=Shape.LONG_DATE_TIME)
    text = _render_codes([TimeMatch("7pm", WHEN), date], None)
    block = text.split("```")[1].strip().splitlines()
    assert block == [f"<t:{UNIX}:t>", f"<t:{UNIX}:F>"], (
        f"each line should follow its own match's shape, got {block!r}"
    )


def test_a_bare_date_converts_when_asked_through_a_command():
    # /time and /timecode are direct requests, so "friday" alone is a
    # date to convert rather than small talk to leave be
    cog = make_cog("Europe/London")
    interaction = make_interaction()
    matches = run(cog._resolve_asked(interaction, "friday"))
    assert matches and matches[0].shape is Shape.LONG_DATE, (
        f"a bare weekday should resolve as a long date, got {matches!r}"
    )
    interaction.response.send_message.assert_not_called()


def test_codes_honour_a_single_chosen_style():
    text = _render_codes([TimeMatch("7pm", WHEN)], ("t",))
    assert f"```\n<t:{UNIX}:t>\n```" in text, f"only style t should appear: {text!r}"
    assert ":F>" not in text and ":R>" not in text, (
        f"default styles leaked into a single-style request: {text!r}"
    )


def test_codes_one_block_line_per_match():
    later = TimeMatch("9pm", WHEN.replace(hour=21))
    text = _render_codes([TimeMatch("7pm", WHEN), later], ("F",))
    block = text.split("```")[1].strip().splitlines()
    assert len(block) == 2, f"expected one code line per match, got {block!r}"


def test_codes_say_when_a_zone_was_borrowed():
    text = _render_codes([TimeMatch("7pm", WHEN, zone="CET")], ("F",))
    assert '"7pm" in CET shows as' in text, (
        f"borrowed zone should be named in the preview: {text!r}"
    )


@pytest.mark.parametrize("name", PERSONAL)
def test_personal_commands_install_on_a_user_and_run_anywhere(name):
    # these three need nothing from a guild, so they travel with whoever
    # installs her on their account. Discord drops a command silently
    # from DMs if either flag is missing, so both are pinned here
    cog = make_cog()
    command = next(c for c in cog.get_app_commands() if c.name == name)
    assert command.allowed_installs.user, f"/{name} is not user-installable"
    assert command.allowed_installs.guild, f"/{name} lost its guild install"
    assert command.allowed_contexts.dm_channel, f"/{name} cannot run in a DM"
    assert command.allowed_contexts.private_channel, (
        f"/{name} cannot run in a group DM or a server she is not in"
    )
    assert command.allowed_contexts.guild, f"/{name} cannot run in a guild"


def test_personal_commands_are_the_only_ones_that_leave_the_guild():
    # anything else in the cog reads the channel or the guild, and would
    # break or leak if it quietly picked up the user-install flag
    cog = make_cog()
    loose = {
        c.name
        for c in cog.get_app_commands()
        if c.allowed_installs is not None and c.allowed_installs.user
    }
    assert loose == set(PERSONAL), f"user-installable set drifted: {loose}"


def test_every_discord_style_is_offered():
    assert set(TIMESTAMP_STYLES) == set("tTdDfFR"), (
        "style picker drifted from Discord's seven timestamp styles"
    )


@pytest.mark.parametrize(
    "content, mentioned",
    [
        ("Scarlet?", False),
        ("scarlett", False),
        ("hey scarlet convert that", False),
        ("scarlet pls", False),
        ("oi scarlett!!", False),
        ("Scarlet, again?", False),
        ("<@999>", True),
        ("<@999> ?", True),
    ],
)
def test_a_bare_call_of_her_name_is_a_nudge(content, mentioned):
    assert is_nudge(content, mentioned), f"{content!r} should read as a nudge"


@pytest.mark.parametrize(
    "content, mentioned",
    [
        ("scarlet 8pm?", False),
        ("scarlet is great", False),
        ("<@999> what time", True),
        ("the scarlet witch", False),
        ("8pm?", False),
    ],
)
def test_her_name_inside_a_sentence_is_not_a_nudge(content, mentioned):
    assert not is_nudge(content, mentioned), f"{content!r} should not be a nudge"


def nudge_in(history, tz_name="Europe/London"):
    cog = make_cog(tz_name=tz_name)
    nudge = make_message("Scarlet?", author_id=2, message_id=100)
    nudge.channel = make_channel(history)
    run(cog.on_message(nudge))
    return nudge


def test_a_nudge_converts_the_latest_message_with_a_time_in_it():
    past = make_message("we were up until 3am", message_id=10)
    chatter = make_message("lmao same", author_id=3, message_id=11)
    nudge = nudge_in([chatter, past])
    past.reply.assert_called_once()
    assert "<t:" in reply_text(past), "the conversion should sit on the message"
    nudge.reply.assert_not_called()
    chatter.reply.assert_not_called()


def test_a_nudge_skips_a_message_she_already_answered():
    older = make_message("raid at 8pm", message_id=10)
    answered = make_message("dinner at 7pm", message_id=11)
    nudge_in([bot_reply_to(11), answered, older])
    answered.reply.assert_not_called()
    older.reply.assert_called_once()
    assert "<t:" in reply_text(older), "the unanswered one should convert"


def test_a_nudge_with_nothing_to_point_at_says_so():
    chatter = make_message("lmao same", message_id=11)
    nudge = nudge_in([chatter])
    nudge.reply.assert_called_once()
    assert "/time" in reply_text(nudge), "should point at /time as the fallback"
    chatter.reply.assert_not_called()


def test_a_nudge_prompts_the_author_for_a_zone():
    cog = make_cog(tz_name=None)
    first = make_message("i was up until 7am", message_id=10)
    nudge = make_message("scarlet?", author_id=2, message_id=100)
    nudge.channel = make_channel([first])
    run(cog.on_message(nudge))
    first.reply.assert_called_once()
    assert "/tz" in reply_text(first), "a nudge should re-ask for the zone"


# @mentioning her in a message with a time converts that message


def mention_message(content, tz_name="Europe/London", author_id=1):
    cog = make_cog(tz_name=tz_name)
    msg = make_message(content, author_id=author_id, mentions=[cog.bot.user])
    run(cog.on_message(msg))
    return msg


def test_a_mention_with_a_time_converts_that_message():
    msg = mention_message("<@999> raid at 8pm?")
    text = reply_text(msg)
    assert "<t:" in text, "a mention is an ask"
    assert '"at 8pm"' in text, f"the quote should be the author's words, got {text!r}"


def test_the_mention_token_never_lands_in_the_quote():
    msg = mention_message("8pm <@999>")
    assert "<@" not in reply_text(msg), "the token is blanked before parsing"


def test_a_mention_from_someone_with_no_zone_asks_for_one():
    msg = mention_message("<@999> 8pm?", tz_name=None)
    assert "/tz" in reply_text(msg), "no zone, so the prompt"


def test_a_mention_with_a_stated_zone_needs_no_database():
    msg = mention_message("<@999> 22:00 CET", tz_name=None)
    assert "<t:" in reply_text(msg)


def test_a_mention_without_a_time_is_left_alone():
    msg = mention_message("<@999> you about?")
    msg.reply.assert_not_called()


def test_a_mention_with_a_time_she_cannot_place_says_so():
    # "in 5 minutes" passes the gate; a zero lead time means it converts,
    # so a time that fails is a bare "noon" from a zone the parser rejects.
    # Easier to force the parser's hand through the mocked zone lookup
    cog = make_cog(tz_name="Europe/London")
    msg = make_message("<@999> noon", mentions=[cog.bot.user])
    with patch("scarlet.cogs.timestamps.extract_times", return_value=[]):
        run(cog.on_message(msg))
    assert "/time" in reply_text(msg), "a failed parse should point at /time"


# Apps > Convert times on a message


def make_interaction(user_id=2):
    interaction = Mock()
    interaction.user.id = user_id
    interaction.response.send_message = AsyncMock()
    return interaction


def menu_on(content, tz_name="Europe/London", author_id=1):
    cog = make_cog(tz_name=tz_name)
    msg = make_message(content, author_id=author_id)
    msg.author.display_name = "Ferris"
    interaction = make_interaction()
    run(cog._convert_menu(interaction, msg))
    return msg, interaction.response.send_message


def test_the_menu_is_put_on_the_tree_when_the_cog_loads():
    cog = make_cog()
    run(cog.cog_load())
    cog.bot.tree.add_command.assert_called_once_with(cog.convert_menu)
    assert cog.convert_menu.name == CONVERT_MENU
    assert cog.convert_menu.guild_only, "no DMs, like the slash commands"
    run(cog.cog_unload())
    cog.bot.tree.remove_command.assert_called_once()


def test_the_menu_converts_publicly_and_confirms_privately():
    msg, sent = menu_on("raid at 8pm?")
    assert "<t:" in reply_text(msg), "the conversion sits on the message"
    assert sent.call_args.kwargs["ephemeral"], "the confirmation is private"
    assert "Done" in sent.call_args.args[0]


def test_the_menu_on_a_message_without_a_time_says_so_privately():
    msg, sent = menu_on("you about?")
    msg.reply.assert_not_called()
    assert sent.call_args.kwargs["ephemeral"]
    assert "don't see a time" in sent.call_args.args[0]


def test_the_menu_names_the_author_when_they_have_no_zone():
    msg, sent = menu_on("raid at 8pm?", tz_name=None)
    msg.reply.assert_not_called()  # the author is not pinged on someone else's ask
    assert sent.call_args.kwargs["ephemeral"]
    assert "Ferris" in sent.call_args.args[0] and "/tz" in sent.call_args.args[0]


def test_the_menu_uses_a_stated_zone_without_the_database():
    msg, _ = menu_on("22:00 CET", tz_name=None)
    assert "<t:" in reply_text(msg)


def test_the_menu_reports_a_channel_it_cannot_post_in():
    cog = make_cog(tz_name="Europe/London")
    msg = make_message("raid at 8pm?")
    msg.reply = AsyncMock(side_effect=discord.Forbidden(Mock(status=403), "no"))
    interaction = make_interaction()
    run(cog._convert_menu(interaction, msg))
    sent = interaction.response.send_message
    assert sent.call_args.kwargs["ephemeral"]
    assert "can't post" in sent.call_args.args[0]


# a "!" directly before a time in a message is an ask


def test_a_marked_time_converts_without_a_mention():
    cog = make_cog(tz_name="Europe/London")
    msg = make_message("raid at !8pm?")
    run(cog.on_message(msg))
    text = reply_text(msg)
    assert "<t:" in text
    quote = text.split(" is ")[0]
    assert quote == '"at 8pm"', f"the quote should not carry the marker, got {quote!r}"


# the listener reads the real clock, so the marked time names tomorrow
# and is in the future at any hour
def test_an_unmarked_time_beside_a_marked_one_is_left_alone():
    cog = make_cog(tz_name="Europe/London")
    msg = make_message("we were up until 3am, !8pm tomorrow")
    run(cog.on_message(msg))
    assert reply_text(msg).count("<t:") == 2, "one phrase: absolute plus relative"
    assert "3am" not in reply_text(msg)


def test_a_marked_time_from_someone_with_no_zone_asks_for_one():
    cog = make_cog(tz_name=None)
    msg = make_message("!8pm?")
    run(cog.on_message(msg))
    assert '"8pm"' in reply_text(msg) and "/tz" in reply_text(msg)


def test_a_bang_that_is_not_on_a_time_stays_silent():
    cog = make_cog(tz_name="Europe/London")
    msg = make_message("8pm! lets go!")
    run(cog.on_message(msg))
    msg.reply.assert_not_called()
