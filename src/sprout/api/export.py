"""Async raw trajectory export for Sprout's public API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sprout.api.errors import ExportError


async def export(
    target: str | Path,
    *,
    output: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Export raw model records for ``target``, always joining the full parent chain.

    When ``output`` is provided, writes the JSONL file only after validating the entire chain.
    """
    import asyncio

    from sprout._run.export import export_records, write_export

    def _run() -> list[dict[str, Any]]:
        records = export_records(target)
        if output is not None:
            write_export(records, output)
        return records

    try:
        return await asyncio.to_thread(_run)
    except (ValueError, OSError) as error:
        raise ExportError(str(error)) from error
