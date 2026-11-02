"""What monitoring needs from this master's database (docs/MONITORING.md): students by state in
the waves running now, and sealed results still waiting for the distributor's receipt.

Counts only: nothing here names a student. Read every few seconds by the metrics loop.
"""

from dataclasses import dataclass

from sqlalchemy import func, select

from master.enums import SessionState, WaveState
from master.models import tables as t
from master.runtime import Runtime

RUNNING = (WaveState.OPEN, WaveState.CLOSING)


@dataclass(frozen=True)
class MasterOps:
    running_waves: int
    sessions: dict[SessionState, int]  # in the running waves
    outbox_waiting: int  # sealed results without a receipt yet


async def master_ops(runtime: Runtime) -> MasterOps:
    async with runtime.db.reader() as session:
        waves = await session.scalar(
            select(func.count()).select_from(t.Wave).where(t.Wave.state.in_(RUNNING))
        )
        rows = await session.execute(
            select(t.ExamSession.state, func.count())
            .join(
                t.Wave,
                (t.Wave.package_id == t.ExamSession.package_id)
                & (t.Wave.number == t.ExamSession.wave),
            )
            .where(t.Wave.state.in_(RUNNING))
            .group_by(t.ExamSession.state)
        )
        outbox = await session.scalar(
            select(func.count())
            .select_from(t.OutboxItem)
            .where(t.OutboxItem.acknowledged_at.is_(None))
        )
    counts = {state: 0 for state in SessionState}
    counts.update({state: int(n) for state, n in rows.all()})
    return MasterOps(int(waves or 0), counts, int(outbox or 0))
