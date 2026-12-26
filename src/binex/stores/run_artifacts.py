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
        self._cached_from: dict[str, dict[str, str]] = {}

    async def get(self, run_id: str, artifact_id: str) -> Artifact | None:
        """The artifact that run *run_id* means by *artifact_id*.

        As :meth:`find`, but if the run does not say where the artifact is (node
        cache hits of older versions, before #235), any one with that id.
        """
        found = await self.find(run_id, artifact_id)
        return found if found is not None else await self._artifact_store.get(artifact_id)

    async def find(self, run_id: str, artifact_id: str) -> Artifact | None:
        """The artifact *artifact_id* that run *run_id* made or reused, or None.

        Its own artifacts come first, then those it took from the node cache,
        then the same for the runs it was replayed or resumed from, nearest first.
        """
        source: str | None = run_id
        visited: set[str] = set()
        while source is not None and source not in visited:
            visited.add(source)
            artifact = (await self._stored_by(source)).get(artifact_id)
            if artifact is None:
                cached_from = (await self._cache_sources(source)).get(artifact_id)
                if cached_from is not None:
                    artifact = (await self._stored_by(cached_from)).get(artifact_id)
            if artifact is not None:
                return artifact
            source = await self._parent(source)
        return None

    async def outputs(self, record: ExecutionRecord | None) -> list[Artifact]:
        """Output artifacts of *record* that are still stored."""
        if record is None:
            return []
        return await self._get_all(
            record.output_run_id or record.run_id, record.output_artifact_refs,
        )

    async def inputs(self, record: ExecutionRecord) -> list[Artifact]:
        """Input artifacts of *record* that are still stored."""
        return await self._get_all(record.run_id, record.input_artifact_refs)

    async def of_run(self, run_id: str) -> list[Artifact]:
        """Everything the nodes of a run put out, also the outputs it reused (#265)."""
        artifacts = list((await self._stored_by(run_id)).values())
        seen = {(a.run_id, a.id) for a in artifacts}
        for record in await self._execution_store.list_records(run_id):
            for artifact in await self.outputs(record):
                if (artifact.run_id, artifact.id) not in seen:
                    seen.add((artifact.run_id, artifact.id))
                    artifacts.append(artifact)
        return artifacts

    async def _get_all(self, run_id: str, refs: list[str]) -> list[Artifact]:
        found = [await self.get(run_id, ref) for ref in refs]
        return [artifact for artifact in found if artifact is not None]

    async def _stored_by(self, run_id: str) -> dict[str, Artifact]:
        if run_id not in self._by_run:
            self._by_run[run_id] = {
                a.id: a for a in await self._artifact_store.list_by_run(run_id)
            }
        return self._by_run[run_id]

    async def _cache_sources(self, run_id: str) -> dict[str, str]:
        """Artifact id -> source run, for the outputs that *run_id* took from the cache."""
        if run_id not in self._cached_from:
            self._cached_from[run_id] = {
                ref: record.output_run_id
                for record in await self._execution_store.list_records(run_id)
                if record.output_run_id is not None
                for ref in record.output_artifact_refs
            }
        return self._cached_from[run_id]

    async def _parent(self, run_id: str) -> str | None:
        if run_id not in self._parents:
            run = await self._execution_store.get_run(run_id)
            self._parents[run_id] = (run.forked_from or run.resumed_from) if run else None
        return self._parents[run_id]


__all__ = ["RunArtifacts"]
