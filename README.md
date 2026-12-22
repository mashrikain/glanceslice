# GlanceSlice V2

GlanceSlice compresses a coding session into a small context packet. An agent can use the images to orient itself, search the snapshot for a symbol, and fetch the original source lines before making a change. V2 adds denser code sheets, searchable anchors, source-backed recompaction, and a local Studio viewer.

![GlanceSlice V2 architecture illustration](docs/images/architecture-v2.png)

## Install from the checkout

Requires Python 3.10 or later. From the GlanceSlice checkout:

```sh
python -m venv .venv
```

Use `.venv/bin/python` on macOS/Linux or `.\.venv\Scripts\python.exe` in PowerShell wherever the examples say `python`.

```sh
python -m pip install -e .
python -m glanceslice.cli compact --workspace . --include-all --objective "Find how snapshots are searched and expanded"
```

Use the returned snapshot ID in these commands. Replace `ANCHOR_ID` with an ID from the search result.

```sh
python -m glanceslice.cli search SNAPSHOT_ID expand
python -m glanceslice.cli expand SNAPSHOT_ID ANCHOR_ID
python -m glanceslice.cli studio
```

Open **http://127.0.0.1:8765** and select the snapshot to explore its map, index, and source. Studio currently uses the HTML in the checkout, so keep the checkout intact. Use the same `--store` before each subcommand if you choose a custom snapshot store. Treat the snapshot store as private when it contains private source or session history.

## Connect a coding agent over MCP

```sh
python -m glanceslice.cli install-config --code-dir .
```

Run this with the checkout's virtual-environment Python. It prints settings with absolute paths. Merge the relevant MCP server entry into your client config and restart the client.

| Client | Generated entry | Where to merge it |
| --- | --- | --- |
| Codex CLI | `codex_config_toml` | `~/.codex/config.toml` |
| Claude Code | `claude_code_mcp_json` | Project-root `.mcp.json` |
| Cursor | `cursor_mcp_json` | Project `.cursor/mcp.json` or user `~/.cursor/mcp.json` |

Use the MCP entries for initial setup. Lifecycle-hook snippets are optional and depend on the host's hook format. The local stdio server can be launched directly with `python -m glanceslice.cli mcp`.

### Prompt for an agent

> Discover the installed GlanceSlice MCP tools. Use `glanceslice_status` to find snapshots for this workspace, or call `glanceslice_compact` with my workspace root and the task objective if you need a fresh one. Use the returned map and index to orient yourself. If `glanceslice_search` is available, search the snapshot for the relevant symbols. Otherwise use the compact index. Before editing or quoting code, use `glanceslice_expand` with the snapshot ID and the candidate anchor or source range and keep the live disk check enabled. If the result is stale, ambiguous, or missing, verify against the current file. Keep snapshot and anchor IDs in handoff notes. If the server offers both recompaction tools, use the brief and apply workflow to rebuild from source and preserve the snapshot lineage.

## How V2 works

- **Control brief** carries the objective, decisions, blockers, next actions, and any pinned source.
- **Visual map and packed sheets** give the agent an overview and denser code views. The renderer explores column layouts and font fallbacks, with provider-specific context estimates.
- **Exact-source store** indexes files, symbols, and history. Search can recover anchors omitted from the compact index. Expand returns verbatim text and can check whether the live file has changed.

For another compaction pass, V2 can prepare a change-aware brief, resolve line citations against disk, and render fresh images from source. This keeps snapshot lineage without re-encoding old images.

## Benchmark

![V2 token estimates by provider profile on the recorded workload. The bars illustrate relative scale.](docs/images/benchmark-v2.png)

The saved scorecard used eight source files (55,793 raw code tokens) plus 8,442 tokens of generated session history. The values below are local estimates for that workload. Each V2 profile includes the control brief, compact index, pinned text, and estimated image tokens.

| Representation | Estimated tokens | Reduction vs full text |
| --- | ---: | ---: |
| Full text | 64,235 | — |
| V2, Claude profile | 7,958 | 87.6% |
| V2, OpenAI profile | 5,101 | 92.1% |
| V2, Gemini profile | 6,101 | 90.5% |

The AST-only index with raw history was 10,144 tokens. The bare AST index was 1,702 tokens and omits history and the visual context. Provider profiles estimate input footprint for this fixture. Actual usage depends on the client and model. The figures do not measure latency, billed cost, or edit accuracy.

## Sample output

![Actual map rendered by GlanceSlice V2 on its own source](docs/images/actual-v2-map.png)
