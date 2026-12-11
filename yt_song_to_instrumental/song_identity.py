import re
import unicodedata

from yt_song_to_instrumental.constants import (
    SONG_IDENTITY_UNICODE_FORM, SONG_IDENTITY_EDGE_PUNCTUATION, SONG_FEATURED_CREDIT_PATTERN,
)


def normalize_song_identity(value: str) -> str:
    """Ignore cosmetic edge punctuation, never remove version qualifiers."""
    return unicodedata.normalize(SONG_IDENTITY_UNICODE_FORM, value).casefold().strip(
        SONG_IDENTITY_EDGE_PUNCTUATION
    ).strip()


def normalize_release_identity(value: str) -> str:
    """Identity for comparing catalog listings of one recording.

    Different listings of the same recording disagree on whether a trailing
    featured-artist credit is part of the title. Only that credit is ignored;
    version qualifiers such as remix or live remain significant.
    """
    return normalize_song_identity(re.sub(SONG_FEATURED_CREDIT_PATTERN, "", value))
