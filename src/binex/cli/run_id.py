"""The RUN_ID argument type: a run id, or ``latest`` for the most recent run."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import click

from binex.cli import get_stores

if TYPE_CHECKING:  # generic only in newer versions of click
    _StrParamType = click.ParamType[str]
else:
    _StrParamType = click.ParamType


async def _latest_run_id() -> str | None:
    store, _ = get_stores()
    try:
        runs = await store.list_runs()
    finally:
        await store.close()
    return max(runs, key=lambda r: r.started_at).run_id if runs else None


class RunIdType(_StrParamType):
    """Replaces ``latest`` with the real id before the command runs.

    Every command argument that takes a run id must use it, so that the
    command only ever sees (and prints) a real id (#220).
    """

    name = "run_id"

    def convert(
        self, value: str, param: click.Parameter | None, ctx: click.Context | None,
    ) -> str:
        if value != "latest":
            return value
        run_id = asyncio.run(_latest_run_id())
        if run_id is None:
            raise click.ClickException("Run 'latest' not found: there are no runs yet.")
        return run_id


RUN_ID = RunIdType()

__all__ = ["RUN_ID", "RunIdType"]
