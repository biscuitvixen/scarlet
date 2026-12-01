"""What this build is: its version, the commit behind it, and the commit's date.

The version comes from the nearest git tag, read by setuptools-scm when
the package is built: 1.0.0 on the tag itself, 1.0.1.dev4+g8fa4a66 four
commits past it. It says what she can do. The commit is provenance: which
exact source produced the container currently running, which is the
thing worth knowing when something misbehaves, since every main build
between two releases carries the same version. Its date is there because
a sha says nothing to a person reading a profile.

The commit and date reach the process as environment variables baked in
at image build time, because the build context carries no git metadata.
Running from a checkout they are usually absent, and the version stands
alone so the line is never blank.

The version and commit go on her profile, under the About Me text,
rewritten once at login when they have changed. The date joins them only
in /version and the startup log, where someone is actually asking.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version

# the version is read from the installed package, which setuptools-scm
# filled in from the tag, so the tag stays the only copy
PACKAGE = "scarlet"

UNKNOWN = "unknown"

# a short commit is enough to find the source and short enough to read out
SHA_LENGTH = 7


def package_version() -> str:
    try:
        return installed_version(PACKAGE)
    except PackageNotFoundError:
        # running from a source tree that was never installed
        return UNKNOWN


def short_sha(sha: str | None) -> str | None:
    """Trim a commit to something readable, None when there isn't one."""
    trimmed = (sha or "").strip()
    return trimmed[:SHA_LENGTH] if trimmed else None


def describe(version: str, sha: str | None = None, date: str | None = None) -> str:
    """`1.0.0 (8fa4a66, 2026-10-05)`, less the date, or the version alone.

    A version between releases carries the commit in its local segment,
    `1.0.1.dev4+g8fa4a66`; that part is dropped because the commit is
    named in full beside it, or is unknown and then so is the segment.
    """
    public = version.split("+", 1)[0]
    trimmed = short_sha(sha)
    if trimmed is None:
        return public
    date = (date or "").strip()
    return f"{public} ({trimmed}, {date})" if date else f"{public} ({trimmed})"


def about_text(about: str, build: str) -> str:
    """The profile text: the tagline, then what is running under it."""
    return f"{about.strip()}\n\nRunning {build}"
