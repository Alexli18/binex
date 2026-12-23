"""Artifacts as the records of a run refer to them."""

from __future__ import annotations

from binex.models.artifact import Artifact
from binex.models.execution import ExecutionRecord
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore


class RunArtifacts:
    """Finds the artifacts that runs refer to, for the length of one operation.

    An artifact id alone does not say which artifact is meant: some adapters name
    it after the node, so every run has the same ids (#233). And a run refers to
    artifacts it does not own, when it reused nodes of an earlier run (#227).

    Runs are read once and kept, so do not hold on to an instance.
    """

    def __init__(self, execution_store: ExecutionStore, artifact_store: ArtifactStore) -> None:
        self._execution_store = execution_store
        self._artifact_store = artifact_store
        self._by_run: dict[str, dict[str, Artifact]] = {}
        self._parents: dict[str, str | None] = {}

    async def get(self, run_id: str, artifact_id: str) -> Artifact | None:
        """The artifact that run *run_id* means by *artifact_id*.

        Its own artifacts come first, then those of the runs it was replayed or
        resumed from, nearest first. Only a node cache hit refers to a run outside
        that chain; its source is not recorded, so there the id has to do.
        """
        source: str | None = run_id
        visited: set[str] = set()
        while source is not None and source not in visited:
            visited.add(source)
            artifact = (await self._stored_by(source)).get(artifact_id)
            if artifact is not None:
                return artifact
            source = await self._parent(source)
        return await self._artifact_store.get(artifact_id)

    async def outputs(self, record: ExecutionRecord | None) -> list[Artifact]:
        """Output artifacts of *record* that are still stored."""
        if record is None:
            return []
        found = [await self.get(record.run_id, ref) for ref in record.output_artifact_refs]
        return [artifact for artifact in found if artifact is not None]

    async def _stored_by(self, run_id: str) -> dict[str, Artifact]:
        if run_id not in self._by_run:
            self._by_run[run_id] = {
                a.id: a for a in await self._artifact_store.list_by_run(run_id)
            }
        return self._by_run[run_id]

    async def _parent(self, run_id: str) -> str | None:
        if run_id not in self._parents:
            run = await self._execution_store.get_run(run_id)
            self._parents[run_id] = (run.forked_from or run.resumed_from) if run else None
        return self._parents[run_id]


__all__ = ["RunArtifacts"]
