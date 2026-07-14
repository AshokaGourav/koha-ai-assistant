"""
Conversation session store (functional requirement #6 - conversation memory).

Stores, per conversation_id:
  * chat history (role/content turns) trimmed to a max length,
  * the last set of Koha results, so that follow-up refinements
    ("only beginner books", "only after 2022") can filter previous results
    instead of restarting the search,
  * the last structured SearchQuery.

Default backend is in-memory with TTL expiry. A Redis-backed implementation
can be dropped in for multi-worker deployments by setting REDIS_URL.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from threading import Lock
from typing import Dict, List, Optional

from models.schemas import BookRecord, SearchQuery


@dataclass
class Turn:
    role: str          # "user" | "assistant"
    content: str


@dataclass
class Session:
    conversation_id: str
    history: List[Turn] = field(default_factory=list)
    last_results: List[BookRecord] = field(default_factory=list)
    last_query: Optional[SearchQuery] = None
    updated_at: float = field(default_factory=time.time)


class SessionStore:
    """In-memory, thread-safe conversation store with idle TTL expiry."""

    def __init__(self, ttl_seconds: int, max_turns: int) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_turns = max_turns
        self._sessions: Dict[str, Session] = {}
        self._lock = Lock()

    def _expire(self) -> None:
        cutoff = time.time() - self.ttl_seconds
        stale = [cid for cid, s in self._sessions.items() if s.updated_at < cutoff]
        for cid in stale:
            self._sessions.pop(cid, None)

    def get_or_create(self, conversation_id: Optional[str]) -> Session:
        with self._lock:
            self._expire()
            if conversation_id and conversation_id in self._sessions:
                session = self._sessions[conversation_id]
                session.updated_at = time.time()
                return session
            cid = conversation_id or uuid.uuid4().hex
            session = Session(conversation_id=cid)
            self._sessions[cid] = session
            return session

    def add_turn(self, conversation_id: str, role: str, content: str) -> None:
        with self._lock:
            session = self._sessions.get(conversation_id)
            if not session:
                return
            session.history.append(Turn(role=role, content=content))
            # Keep only the last `max_turns` turns to bound token usage.
            if len(session.history) > self.max_turns:
                session.history = session.history[-self.max_turns :]
            session.updated_at = time.time()

    def set_results(
        self,
        conversation_id: str,
        results: List[BookRecord],
        query: SearchQuery,
    ) -> None:
        with self._lock:
            session = self._sessions.get(conversation_id)
            if not session:
                return
            session.last_results = results
            session.last_query = query
            session.updated_at = time.time()

    def clear(self, conversation_id: str) -> None:
        with self._lock:
            self._sessions.pop(conversation_id, None)

    def history_as_messages(self, conversation_id: str) -> List[Dict[str, str]]:
        with self._lock:
            session = self._sessions.get(conversation_id)
            if not session:
                return []
            return [{"role": t.role, "content": t.content} for t in session.history]
