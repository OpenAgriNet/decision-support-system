"""Reads an init, support or status reply so no personal value gets past it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from dss.adapters.invocation.replies import MALFORMED_RESPONSE
from dss.core.forms.models import ActionReply
from dss.core.forms.service import mask_reply_pii
from dss.core.redaction.visibility import Visibility

type AttributesReader = Callable[[object], dict[str, Any]]


@dataclass(frozen=True)
class ActionReplyReader:
    """Reads a reply with every held value concealed, then the pack's marked
    fields tagged, so neither the debug line nor the caller sees one."""

    read_attributes: AttributesReader
    visibility: Visibility
    marked_paths: tuple[str, ...]
    action: str

    def read(self, response: httpx.Response) -> ActionReply:
        masked = mask_reply_pii(
            self.read_attributes(self.visibility.conceal_body(response.json())),
            marked_paths=self.marked_paths,
            action=self.action,
        )
        return ActionReply(attributes=masked.attributes, visibility=masked.visibility)

    def body_to_log(self, response: httpx.Response) -> object:
        # Read again for the log: a parse is cheap, and `_post` stays one shape.
        # A reply it cannot read is logged without its body: no fields to tag.
        try:
            return self.read(response).attributes
        except MALFORMED_RESPONSE:
            return None
