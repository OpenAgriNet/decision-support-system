from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic.alias_generators import to_camel

from dss.adapters.network_common import SourceReference, extract_source_reference
from dss.core.forms.models import ActionReply
from dss.core.forms.service import mask_reply_pii
from dss.core.provider_discovery.models import DiscoveredAnswer
from dss.core.redaction.visibility import Visibility

# What a reply that cannot be read raises, whichever step fails.
MALFORMED_RESPONSE = (json.JSONDecodeError, UnicodeDecodeError, ValidationError)


class _WireModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, frozen=True)


class _Resource(_WireModel):
    id: str
    resource_attributes: dict[str, Any]

    @field_validator("resource_attributes")
    @classmethod
    def _require_a_type(cls, attributes: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(attributes.get("@type"), str):
            raise ValueError("resourceAttributes has no @type string")
        return attributes


class _SelectCommitment(_WireModel):
    resources: list[_Resource]


class _SelectContract(_WireModel):
    commitments: list[_SelectCommitment]


class _SelectMessage(_WireModel):
    contract: _SelectContract


class _SelectReply(_WireModel):
    message: _SelectMessage


class _Commitment(_WireModel):
    commitment_attributes: dict[str, Any]


class _CommitmentContract(_WireModel):
    commitments: Annotated[list[_Commitment], Field(min_length=1)]


class _CommitmentMessage(_WireModel):
    contract: _CommitmentContract


class _CommitmentReply(_WireModel):
    message: _CommitmentMessage


class _Support(_WireModel):
    channels: Annotated[list[dict[str, Any]], Field(min_length=1)]


class _SupportMessage(_WireModel):
    support: _Support


class _SupportReply(_WireModel):
    message: _SupportMessage


def read_select_answers(
    body: object, *, provider_id: str, provider_name: str
) -> list[DiscoveredAnswer]:
    """A resource's id may be the provider's own, not the one selected. Every
    resource goes in ``attributes["resources"]``, even when there is one."""

    reply = _SelectReply.model_validate(body)
    grouped: dict[SourceReference | None, list[_Resource]] = {}
    for commitment in reply.message.contract.commitments:
        for resource in commitment.resources:
            source = extract_source_reference(resource.resource_attributes)
            grouped.setdefault(source, []).append(resource)

    return [
        _to_answer(
            resources,
            provider_id=provider_id,
            provider_name=provider_name,
            source=source,
        )
        for source, resources in grouped.items()
    ]


def read_support_channel(body: object) -> dict[str, Any]:
    """The reply rides where the request did: the first support channel."""

    return _SupportReply.model_validate(body).message.support.channels[0]


def read_commitment_attributes(body: object) -> dict[str, Any]:
    reply = _CommitmentReply.model_validate(body)
    return reply.message.contract.commitments[0].commitment_attributes


def _to_answer(
    resources: list[_Resource],
    *,
    provider_id: str,
    provider_name: str,
    source: SourceReference | None,
) -> DiscoveredAnswer:
    first = resources[0]
    return DiscoveredAnswer(
        provider_id=provider_id,
        provider_name=provider_name,
        capability=first.resource_attributes["@type"],
        resource_id=first.id,
        attributes={
            "resources": [
                {"id": resource.id, **resource.resource_attributes}
                for resource in resources
            ]
        },
        # Each resource keeps its own validity in `attributes`.
        validity=None,
        source_id=source.source_id if source else None,
        source_name=source.source_name if source else None,
        source_url=source.source_url if source else None,
    )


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
