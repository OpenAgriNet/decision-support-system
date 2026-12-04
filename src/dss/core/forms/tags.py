"""How a form's or a reply's personal value is named once it is a tag."""

from __future__ import annotations

import re

_CAMEL_BREAK = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NOT_TAG_CHARACTER = re.compile(r"[^a-z0-9]+")


def tag_for(source: str, action: str, field_name: str, position: int) -> str:
    # Named after the action and the field, so a log shows which field a tag
    # hides, and two forms or a form and a reply never share one.
    # Numbered by the field's place, so two names that read alike still differ.
    words = _CAMEL_BREAK.sub("_", field_name).lower()
    name = _NOT_TAG_CHARACTER.sub("_", words).strip("_")
    return f"«{source}_{action}_{name}_{position}»"
