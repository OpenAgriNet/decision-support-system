"""Reads and writes a pack's dotted paths (`case.reply`) in a nested body."""

from __future__ import annotations

from collections.abc import Mapping


def value_at(body: Mapping[str, object], path: str) -> object:
    node: object = body
    for segment in path.split("."):
        if not isinstance(node, Mapping):
            return None
        node = node.get(segment)
    return node


def set_at(body: dict, path: str, value: object) -> None:
    *parents, leaf = path.split(".")
    node = body
    for segment in parents:
        node = node.setdefault(segment, {})
    node[leaf] = value
