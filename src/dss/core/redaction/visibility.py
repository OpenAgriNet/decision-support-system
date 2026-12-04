"""The one object that holds a turn's real values.

Built each turn and thrown away with it. It goes to two places. The call to a
provider uses it twice:

- ``reveal`` swaps each tag it holds for the real value in the request body. A
  tag it does not hold (a destroyed Aadhaar) goes out as the tag.
- ``conceal`` swaps a real value back to its tag when the provider echoes it
  ("status for 9876543210"), so it does not re-enter prompts, traces or logs.
  Numbers the farmer did not type, like a KVK officer's, are left alone. A
  credential is hidden only where it stands alone, so an OTP of 2026 leaves
  "2026-12-04" and "Rs 20265" as they are.

The farmer's own answer uses it once, through ``StreamReveal``: the tags the
composer wrote are swapped back as the answer goes out, so the farmer reads
their own number, not «phone_1». The audit record keeps the tags.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from dss.core.redaction.normalise import Shadow, join_number_gaps, national_part

TAG = re.compile(r"«[a-z][a-z0-9_]*_\d+»")
# The start of a tag that has not closed yet — «, then only tag characters.
_OPEN_TAG = re.compile(r"«[a-z0-9_]*\Z")


@dataclass(frozen=True, slots=True)
class Visibility:
    values: Mapping[str, str]  # tag → real value
    # Tags of short secrets like an OTP: matched only as a whole token, since a
    # 4-digit value would otherwise match inside dates, amounts and ids.
    credentials: frozenset[str] = frozenset()

    def merged_with(self, other: Visibility) -> Visibility:
        return Visibility(
            values={**self.values, **other.values},
            credentials=self.credentials | other.credentials,
        )

    def reveal(self, body: Any) -> Any:
        """A copy of ``body`` with every held tag swapped for its value."""

        if isinstance(body, str):
            return TAG.sub(lambda m: self.values.get(m.group(), m.group()), body)
        if isinstance(body, Mapping):
            return {key: self.reveal(item) for key, item in body.items()}
        if isinstance(body, list | tuple):
            return type(body)(self.reveal(item) for item in body)
        return body

    def conceal_body(self, body: Any) -> Any:
        """A copy of a parsed provider reply with every held value hidden.

        Walks the parsed JSON rather than the raw text: a phone sent back as a
        bare number would otherwise become «phone_1» outside any quotes, and
        the reply would no longer parse."""

        if isinstance(body, str):
            return self.conceal(body)
        if isinstance(body, bool):
            return body
        if isinstance(body, int) and str(body) in self.values.values():
            return self.conceal(str(body))
        if isinstance(body, Mapping):
            return {key: self.conceal_body(item) for key, item in body.items()}
        if isinstance(body, list | tuple):
            return type(body)(self.conceal_body(item) for item in body)
        return body

    def conceal(self, text: str) -> str:
        """``text`` with every held value swapped back to its tag however it is
        spaced (``98765 43210`` hides as ``9876543210`` does). A credential is
        matched in the text as written, never across a gap."""

        if not self.values:
            return text

        joined = join_number_gaps(text)
        spans = [
            span
            for tag, value in self.values.items()
            for span in (
                _spans_of(_whole_token(value), text, tag)
                if tag in self.credentials
                else _joined_spans_of(_echo(value), joined, tag)
            )
        ]
        return _replace_spans(text, spans)


type _Span = tuple[int, int, str]  # start, end, the tag that replaces it


def _spans_of(pattern: re.Pattern[str], text: str, tag: str) -> list[_Span]:
    return [(match.start(), match.end(), tag) for match in pattern.finditer(text)]


def _joined_spans_of(pattern: re.Pattern[str], joined: Shadow, tag: str) -> list[_Span]:
    return [
        (*joined.map_to_original(match.start(), match.end()), tag)
        for match in pattern.finditer(joined.text)
    ]


def _replace_spans(text: str, spans: list[_Span]) -> str:
    """``text`` with each span swapped for its tag. Of two spans that overlap,
    the one that starts first wins, then the longer."""

    out: list[str] = []
    last = 0
    for start, end, tag in sorted(spans, key=lambda s: (s[0], s[0] - s[1])):
        if start < last:
            continue
        out.append(text[last:start])
        out.append(tag)
        last = end
    out.append(text[last:])
    return "".join(out)


def _written_forms_pattern(value: str) -> str:
    """The value as written, or as it reads inside a JSON string, where a quote
    or a line break in a farmer's complaint comes back escaped."""

    escaped = json.dumps(value, ensure_ascii=False)[1:-1]
    forms = {value, escaped}
    return "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))


def _whole_token(value: str) -> re.Pattern[str]:
    # Not part of a word, a decimal, a date, a time or a path-like id. A colon
    # after a word is a label ("OTP:4821"); after a digit, a time.
    return re.compile(
        rf"(?<![\w.,\-/])(?<!\d:)(?:{_written_forms_pattern(value)})(?![\w\-/:]|[.,]\d)"
    )


def _echo(value: str) -> re.Pattern[str]:
    """How a held value can come back. A number the farmer wrote with a country
    code can come back with it, with another code, or as the bare ten digits."""

    national = national_part(value)
    if national is not None:
        return re.compile(rf"(?<![\w+])(?:(?:\+|00)\d{{1,3}})?{national}(?!\w)")
    return re.compile(
        rf"(?<!\w)(?:{_written_forms_pattern(value)})(?!\w)", re.IGNORECASE
    )


class StreamReveal:
    """Reveals an answer that arrives in pieces.

    A tag can be split across two pieces («pho + ne_1»). The unfinished end of
    a piece is held back until the next one shows whether it is a tag, so the
    farmer never sees half a tag. ``flush`` returns whatever is still held."""

    def __init__(self, visibility: Visibility) -> None:
        self._visibility = visibility
        self._held = ""

    def feed(self, piece: str) -> str:
        text = self._held + piece
        self._held = ""
        if self._visibility.values:
            opening = _OPEN_TAG.search(text)
            if opening is not None:
                self._held = text[opening.start() :]
                text = text[: opening.start()]
        return self._visibility.reveal(text)

    def flush(self) -> str:
        held, self._held = self._held, ""
        return held


# Shorter raw values would hide unrelated text, and are no secret worth it.
_MIN_WITHHELD_LENGTH = 3


def withholding(raw_values: Iterable[str]) -> Visibility:
    """Raw values not yet given their tags, each hidden where it stands alone.
    The tags are never revealed: nothing that holds them is sent anywhere."""

    kept = sorted({value for value in raw_values if len(value) >= _MIN_WITHHELD_LENGTH})
    tags = {f"«withheld_{position}»": value for position, value in enumerate(kept, 1)}
    return Visibility(values=tags, credentials=frozenset(tags))


# Holds nothing: every tag goes out as the tag. What a provider call gets when
# no map is handed to it, so forgetting one fails closed.
NOTHING_HELD = Visibility(values={})
