"""``StepCheckpointPolicy``: one snapshot of the sandbox for each reply of the model.

The gateway shows the policy each model request before it forwards the request. The agent sends request
k+1 only after it has run every tool call of reply k and saved its conversation. So a capture at that
moment holds the whole of step k. The last step has no next request, and ``capture_final`` captures it.

Each step gets one ``checkpoint.captured`` record in the journal, with ``source`` ``gateway``. A failed
capture gets an empty ``snapshot_id``, never the id of an earlier step, and the trial goes on.

``close`` ends the run. It cancels a request that the provider has not answered, and returns when the
journal has the gateway's record of it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from sprout._run.control import RunControl
from sprout._run.events import CHECKPOINT_CAPTURED
from sprout._run.journal import JournalWriter
from sprout.gateway.server import GATEWAY_EVENT, LocalReply, messages_digest
from sprout.harbor.contracts import SandboxLostError

#: Seconds that ``close`` waits for the record of a cancelled request. An agent that does not read the
#: gateway's answer can delay it.
_CANCEL_TIMEOUT_S = 10.0


class StepCheckpointPolicy:
    """The ``RequestPolicy`` of a gateway that captures each step, and can insert one reply."""

    def __init__(
        self,
        *,
        journal: JournalWriter,
        take_snapshot: Callable[[str], str | None] | None,
        session_ckpt: str,
        first_step: int = 1,
        inserted_message: dict[str, Any] | None = None,
        on_fatal: Callable[[SandboxLostError], None] | None = None,
    ) -> None:
        """``take_snapshot`` makes a snapshot by name and returns its id, or None if it failed.

        ``first_step`` is k+1 after a resume from step k. ``inserted_message`` answers the first
        request locally without calling the provider. ``on_fatal`` runs on ``SandboxLostError``."""
        #: Its stop cancels the request that the gateway forwards.
        self.control = RunControl()
        self.first_step = first_step
        self._journal = journal
        self._take_snapshot = take_snapshot
        self._session_ckpt = session_ckpt
        self._on_fatal = on_fatal
        self._lock = threading.Condition()
        #: The requests that the gateway forwards now, and has not recorded.
        self._open_requests = 0
        self._step = first_step - 1
        #: The digest of the latest request, whose reply begins the next step. None before the first one.
        self._latest: str | None = None
        #: Assistant message returned locally for the initial history until the history advances.
        self._pending_message = inserted_message
        #: Guards ``_fatal_error`` independently of ``_lock`` so the event loop never blocks on snapshots.
        self._fatal_lock = threading.Lock()
        self._fatal_error: SandboxLostError | None = None
        journal.subscribe(self._count_recorded_request)

    @property
    def fatal_error(self) -> SandboxLostError | None:
        """The first latched ``SandboxLostError``, if snapshot capture aborted the run."""
        with self._fatal_lock:
            return self._fatal_error

    def _latch_fatal(self, error: SandboxLostError) -> bool:
        """Store ``error`` if none is latched yet; return True iff this call latched it."""
        with self._fatal_lock:
            if self._fatal_error is not None:
                return False
            self._fatal_error = error
            return True

    def prepare_model_request(self, payload: dict[str, Any], /) -> dict[str, Any] | LocalReply:
        """Capture the step before this request, and return ``payload`` or the pending local reply.

        Other messages than in the latest request prove that the model replied to it. The same messages
        are a retry, and capture nothing. Raises ``ValueError`` after ``close`` or fatal abort."""
        digest = messages_digest(payload)
        fatal: SandboxLostError | None = None
        first_fatal = False
        with self._lock:
            latched = self.fatal_error
            if latched is not None:
                raise ValueError(f"sandbox lost: {latched}")
            if self.control.reason is not None:
                raise ValueError(self.control.reason)
            if self._latest is not None and digest != self._latest:
                try:
                    self._capture(final=False)
                except SandboxLostError as error:
                    first_fatal = self._latch_fatal(error)
                    fatal = error
                else:
                    self._pending_message = None
            if fatal is None:
                self._latest = digest
                self._open_requests += 1
                if self._pending_message is not None:
                    return LocalReply(message=self._pending_message)
        if fatal is not None:
            self._trigger_fatal(fatal, notify=first_fatal)
            raise ValueError(f"sandbox lost: {fatal}") from fatal
        return payload

    def capture_final(self) -> None:
        """Capture the last step. Call it once, after the agent exited without an error."""
        fatal: SandboxLostError | None = None
        first_fatal = False
        with self._lock:
            latched = self.fatal_error
            if latched is not None:
                raise latched
            if self._latest is None:
                if self._pending_message is not None:
                    raise ValueError(
                        "the assistant message was not inserted: the agent sent no model request "
                        "(resuming from the final step of a finished conversation is not supported)"
                    )
                return
            try:
                self._capture(final=True)
            except SandboxLostError as error:
                first_fatal = self._latch_fatal(error)
                fatal = error
        if fatal is not None:
            self._trigger_fatal(fatal, notify=first_fatal)
            raise fatal

    def close(self) -> None:
        """Cancel each open request, and wait for its record and for a capture in progress.

        The sandbox can outlive the run, and OpenHands sends a cancelled request again. Such a late
        request gets a 400, because its record and its snapshot would come after the end of the journal."""
        self.control.request_stop("the agent's run is over")
        with self._lock:
            self._lock.wait_for(lambda: self._open_requests == 0, timeout=_CANCEL_TIMEOUT_S)

    def _trigger_fatal(self, error: SandboxLostError, *, notify: bool) -> None:
        """Stop future requests outside ``_lock`` and invoke ``on_fatal`` once."""
        self.control.request_stop(f"sandbox lost: {error}")
        if notify and self._on_fatal is not None:
            self._on_fatal(error)

    def _count_recorded_request(self, record: dict[str, Any]) -> None:
        """The gateway writes one record for each forwarded, failed, or locally answered request."""
        if record["type"] == GATEWAY_EVENT:
            with self._lock:
                self._open_requests -= 1
                self._lock.notify_all()

    def _capture(self, *, final: bool) -> None:
        self._step += 1
        if self._take_snapshot is None:
            return
        try:
            snapshot_id = self._take_snapshot(f"step-{self._step}")
        except SandboxLostError:
            self._journal.emit(
                CHECKPOINT_CAPTURED,
                step=self._step,
                snapshot_id="",
                captured=False,
                reason="sandbox_lost",
                disk_only=True,
                final=final,
                session_ckpt=self._session_ckpt,
                source="gateway",
            )
            raise
        self._journal.emit(
            CHECKPOINT_CAPTURED,
            step=self._step,
            snapshot_id=snapshot_id or "",
            captured=snapshot_id is not None,
            reason="failed" if snapshot_id is None else "captured",
            disk_only=True,
            final=final,
            session_ckpt=self._session_ckpt,
            source="gateway",
        )
