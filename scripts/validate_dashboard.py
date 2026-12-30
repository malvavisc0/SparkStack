#!/usr/bin/env python3
"""Validate the provisioned Grafana dashboard before it reaches the stack."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "config/grafana/dashboards/sparkstack.json"


def fail(message: str) -> None:
    raise SystemExit(f"dashboard validation failed: {message}")


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH
    try:
        dashboard = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        fail(str(error))

    panels = dashboard.get("panels")
    if not isinstance(panels, list) or not panels:
        fail("no panels")

    ids: set[int] = set()
    boxes: list[tuple[int, str, int, int, int, int]] = []

    for panel in panels:
        if not isinstance(panel, dict):
            fail("non-object panel")
        pid = panel.get("id")
        title = panel.get("title")
        ptype = panel.get("type")
        if not isinstance(pid, int):
            fail(f"panel has non-integer id: {pid!r}")
        if pid in ids:
            fail(f"duplicate panel id {pid}")
        ids.add(pid)
        if not isinstance(title, str) or not title:
            fail(f"panel {pid} has no title")
        if not isinstance(ptype, str) or not ptype:
            fail(f"panel {pid} has no type")

        grid = panel.get("gridPos")
        if not isinstance(grid, dict):
            fail(f"panel {pid} ({title}) has no gridPos")
        try:
            x, y, w, h = (int(grid[key]) for key in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            fail(f"panel {pid} ({title}) has invalid gridPos")
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 24:
            fail(f"panel {pid} ({title}) has out-of-bounds gridPos {grid}")
        boxes.append((pid, title, x, y, w, h))

        if ptype == "row":
            continue

        targets = panel.get("targets")
        if not isinstance(targets, list) or not targets:
            fail(f"panel {pid} ({title}) has no targets")
        ref_ids: set[str] = set()
        for target in targets:
            if not isinstance(target, dict):
                fail(f"panel {pid} ({title}) has a non-object target")
            ref_id = target.get("refId")
            expr = target.get("expr")
            if not isinstance(ref_id, str) or not ref_id or ref_id in ref_ids:
                fail(f"panel {pid} ({title}) has an invalid/duplicate refId")
            ref_ids.add(ref_id)
            if not isinstance(expr, str) or not expr.strip():
                fail(f"panel {pid} ({title}) target {ref_id} has no expr")

    for index, left in enumerate(boxes):
        pid, title, x, y, w, h = left
        for other in boxes[index + 1 :]:
            opid, otitle, ox, oy, ow, oh = other
            if x < ox + ow and ox < x + w and y < oy + oh and oy < y + h:
                fail(f"panels overlap: {pid} ({title}) and {opid} ({otitle})")

    print(f"dashboard ok: {len(panels)} panels, {len(ids)} unique ids, no overlaps")


if __name__ == "__main__":
    main()
