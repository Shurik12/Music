"""Build LRC lyric files from YouTube Music lyrics.

Android players (Musicolet, Poweramp, AIMP, Symfonium, Oto, …) look for a
``.lrc`` file next to the audio file with the same base name, so
``Artist - Title.mp3`` pairs with ``Artist - Title.lrc``. Timed lyrics turn
that file into a clickable transcript: tapping a line seeks to its timestamp.

This module only formats text — fetching lyrics from the YouTube Music API and
writing the file next to a download lives in :mod:`src.ytmusic`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional

#: Metadata tag used for the "made by" header line of generated files.
LRC_BY = "YouTube Music"


def lrc_path_for(audio_path: str | Path) -> Path:
    """Return the ``.lrc`` sidecar path for an audio file."""
    return Path(audio_path).with_suffix(".lrc")


def format_timestamp(ms: int) -> str:
    """Format milliseconds as an LRC timestamp, e.g. ``[01:02.34]``."""
    ms = max(0, int(ms))
    minutes, rest = divmod(ms, 60_000)
    seconds, millis = divmod(rest, 1_000)
    return f"[{minutes:02d}:{seconds:02d}.{millis // 10:02d}]"


def _header(title: Optional[str], artist: Optional[str],
            album: Optional[str], source: Optional[str]) -> list[str]:
    lines = []
    if title:
        lines.append(f"[ti:{title}]")
    if artist:
        lines.append(f"[ar:{artist}]")
    if album:
        lines.append(f"[al:{album}]")
    lines.append(f"[by:{LRC_BY}]")
    if source:
        # ytmusicapi reports e.g. "Source: Musixmatch"; keep the provider name.
        lines.append(f"[re:{source.removeprefix('Source: ')}]")
    lines.append("[offset:0]")
    return lines


def _lyric_data(lyrics: Any) -> tuple[Any, bool, Optional[str]]:
    """Split a ytmusicapi ``Lyrics``/``TimedLyrics`` mapping into its parts."""
    if isinstance(lyrics, dict):
        return (
            lyrics.get("lyrics"),
            bool(lyrics.get("hasTimestamps")),
            lyrics.get("source"),
        )
    return (
        getattr(lyrics, "lyrics", lyrics),
        bool(getattr(lyrics, "hasTimestamps", False)),
        getattr(lyrics, "source", None),
    )


def _timed_lines(data: Iterable[Any]) -> Iterable[tuple[int, str]]:
    for line in data:
        if isinstance(line, dict):
            text = line.get("text", "")
            start = line.get("start_time", 0)
        else:
            text = getattr(line, "text", "")
            start = getattr(line, "start_time", 0)
        text = str(text).replace("\r", "").strip()
        if text:
            yield int(start), text


def format_lrc(
    lyrics: Any,
    *,
    title: Optional[str] = None,
    artist: Optional[str] = None,
    album: Optional[str] = None,
) -> str:
    """Render ytmusicapi lyrics as LRC text.

    Timed lyrics get ``[mm:ss.xx]`` prefixes (clickable in the player); plain
    lyrics are emitted as untagged lines so the text is still shown, just
    without sync.
    """
    data, has_timestamps, source = _lyric_data(lyrics)
    lines = _header(title, artist, album, source)

    if has_timestamps and isinstance(data, (list, tuple)):
        body = [f"{format_timestamp(start)}{text}" for start, text in _timed_lines(data)]
    else:
        body = [line.rstrip() for line in str(data or "").splitlines()]

    # No lyrics text at all (instrumental / API returned None): do not write a
    # header-only file — the caller treats an empty string as "no lyrics".
    if not any(line.strip() for line in body):
        return ""

    lines.extend(body)
    return "\n".join(lines).rstrip() + "\n"
