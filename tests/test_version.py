import pytest

from scarlet.version import about_text, describe, short_sha


@pytest.mark.parametrize(
    "sha, expected",
    [
        ("1f65e17abcdef", "1f65e17"),
        ("1f65e17", "1f65e17"),
        ("  1f65e17  ", "1f65e17"),
        ("", None),
        (None, None),
    ],
)
def test_a_commit_is_trimmed_to_something_readable(sha, expected):
    assert short_sha(sha) == expected, f"{sha!r} trimmed wrongly"


def test_the_version_commit_and_date_name_the_build():
    assert (
        describe("1.0.0", "8fa4a66abc", "2026-10-05") == "1.0.0 (8fa4a66, 2026-10-05)"
    )


def test_the_date_is_left_off_when_absent():
    assert describe("1.0.0", "8fa4a66abc") == "1.0.0 (8fa4a66)", "no date, no comma"
    assert describe("1.0.0", "8fa4a66abc", "  ") == "1.0.0 (8fa4a66)", "blank is absent"


def test_the_version_stands_alone_for_a_checkout():
    # running from a checkout, where nothing bakes the commit in
    assert describe("1.0.0", "") == "1.0.0", "an absent commit leaves the version"
    assert describe("1.0.0", None, "2026-10-05") == "1.0.0", "a date alone is noise"


# between releases setuptools-scm appends the commit as a local segment;
# shown beside the full commit it would say the same thing twice
def test_the_local_segment_is_dropped_from_a_development_version():
    assert describe("1.0.1.dev4+g8fa4a66", "8fa4a66abc") == "1.0.1.dev4 (8fa4a66)"
    assert describe("1.0.1.dev4+g8fa4a66.d20261201", None) == "1.0.1.dev4", (
        "the segment goes even when no commit is named beside it"
    )


def test_the_profile_text_keeps_the_tagline_above_the_build():
    text = about_text("I may not be real - but I am still fluffy!  ", "1.0.0 (8fa4a66)")
    assert text == (
        "I may not be real - but I am still fluffy!\n\nRunning 1.0.0 (8fa4a66)"
    )


def test_the_version_command_is_gated_to_managers():
    # which build is running is an operator's question, and the gate is the
    # kind of thing that breaks without anything failing
    import asyncio

    import discord
    from discord.ext import commands

    from scarlet.cogs.general import General

    async def main():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        await bot.add_cog(General(bot))
        return next(c for c in bot.tree.get_commands() if c.name == "version")

    command = asyncio.run(main())
    assert command.guild_only, "asking which build is running is a server question"
    assert command.default_permissions == discord.Permissions(manage_guild=True), (
        "/version should default to Manage Server only"
    )
