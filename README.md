# GlanceSlice

GlanceSlice helps coding agents find their way around a codebase and recover the original source when they need it. V1 produces a text brief, a visual map and code sheets, and an index of source anchors that resolve to exact text.

![GlanceSlice v1 architecture](docs/images/three-planes.png)

## Quick start

Requires Python 3.10 or later. Run these commands from the repository root.

```sh
python -m venv .venv
```

On Windows PowerShell, use `.\.venv\Scripts\python.exe` in place of `python` below. On macOS or Linux, use `.venv/bin/python`.

```sh
python -m pip install -e .
python -m glanceslice.cli --store .glanceslice-snapshots compact --workspace . --include-all --objective "Map the codebase and find relevant source"
python -m glanceslice.cli --store .glanceslice-snapshots status
```

The compact command prints a snapshot ID and the output paths for the architecture map and code sheets. Use a symbol or anchor from that snapshot to retrieve the corresponding source. Anchor IDs are snapshot-specific.

```sh
python -m glanceslice.cli --store .glanceslice-snapshots expand SNAPSHOT_ID ANCHOR_ID
```

![From map to exact source](docs/images/anchor-lookup.png)

## What v1 verifies

In a smoke test against its own source tree, GlanceSlice generated a map and code sheets. Expanding `S10` returned 512 bytes that matched the original source. The images above explain the architecture and that lookup.

Local snapshot stores can contain full source text. Keep the store private when analyzing private code. Token accounting is an estimate and depends on the selected provider profile.
