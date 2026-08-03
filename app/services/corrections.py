from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.observation import Observation
from app.services.errors import ConflictError, NotFoundError
from app.services.quality import active_record_key


def _lock_row(session: Session, observation_id: str) -> Observation | None:
    return session.scalars(
        select(Observation)
        .where(Observation.observation_id == observation_id)
        .with_for_update()
    ).first()


def lock_correction_chain(
    session: Session, corrects_observation_id: str
) -> tuple[Observation, Observation, list[Observation]]:
    """Lock every record in a correction chain and return (root, active, members).

    The chain is rooted at the original observation (``corrected_id IS NULL``).
    All members are locked with ``SELECT ... FOR UPDATE`` so that concurrent
    corrections against the same chain are serialized.  On SQLite the clause is
    ignored but write transactions are already serialized; a busy timeout on the
    engine makes the second writer wait and then observe the committed winner.
    """
    target = _lock_row(session, corrects_observation_id)
    if target is None:
        raise NotFoundError(
            f"corrects_observation_id '{corrects_observation_id}' does not exist"
        )

    members: list[Observation] = []
    locked_ids: set[int] = set()

    current: Observation | None = target
    while current is not None and current.id not in locked_ids:
        members.append(current)
        locked_ids.add(current.id)
        if current.corrected_id is None:
            break
        parent = session.get(Observation, current.corrected_id, with_for_update=True)
        current = parent

    root = next(m for m in members if m.corrected_id is None)

    frontier = [root.id]
    while frontier:
        children = session.scalars(
            select(Observation)
            .where(Observation.corrected_id.in_(frontier))
            .with_for_update()
        ).all()
        next_frontier: list[int] = []
        for child in children:
            if child.id not in locked_ids:
                members.append(child)
                locked_ids.add(child.id)
                next_frontier.append(child.id)
        frontier = next_frontier

    active = max(
        members,
        key=lambda r: active_record_key(
            r.quality.rank, r.received_at, r.id
        ),
    )
    return root, active, members


def assert_expected_predecessor(
    active: Observation, expected_active_observation_id: str | None
) -> None:
    """Enforce the optimistic-concurrency predecessor.

    When the client supplies an expected active head, it must match the chain's
    current active observation.  A mismatch raises a stable
    ``stale_active_predecessor`` conflict carrying the current head so the client
    can refresh and retry.
    """
    if expected_active_observation_id is None:
        return
    if active.observation_id != expected_active_observation_id:
        raise ConflictError(
            "The expected active predecessor is no longer current; another correction "
            f"became active (current active: {active.observation_id}).",
            code="stale_active_predecessor",
            extra={"current_active_observation_id": active.observation_id},
        )
