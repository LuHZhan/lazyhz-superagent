"""Normalized input from a source thread."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Trigger:
    source: str
    source_instance: str
    event_id: str
    thread_id: str
    issue: str
    title: str
    actor_id: str
    content: str
    task_id: str | None = None
    reply_to: str | None = None
    description: str = ""
