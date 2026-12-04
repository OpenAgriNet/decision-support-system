"""Reads an init, support or status reply so no personal value gets past it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from dss.core.forms.masking import ReplyMarks
from dss.core.forms.models import ActionReply
from dss.core.redaction.visibility import Visibility

type AttributesReader = Callable[[object], dict[str, Any]]


@dataclass(frozen=True)
class ActionReplyReader:
    """Reads a reply with every held value concealed, then the pack's marked
    fields tagged, so neither the debug line nor the caller sees one."""

    read_attributes: AttributesReader
    visibility: Visibility
    reply_marks: ReplyMarks

    def read(self, response: httpx.Response) -> ActionReply:
        masked = self.reply_marks.mask(
            self.read_attributes(self.visibility.conceal_body(response.json()))
        )
        return ActionReply(attributes=masked.attributes, visibility=masked.visibility)
