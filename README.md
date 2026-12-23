# GlanceSlice v3

GlanceSlice turns a long coding session into a compact handoff. V3 takes a session transcript and the workspace, keeps the task and important decisions in a brief, and gives the next session a snapshot ID it can use to find relevant history and retrieve exact source.

![A coding-session transcript becomes a snapshot that carries a decision and its source into the next session.](docs/images/glanceslice-v3-overview.png)

## Install and try it

Requires Python 3.10 or later. From the repository checkout, create and activate a virtual environment, then install GlanceSlice.

```sh
python -m venv .venv
```

Activate it with `source .venv/bin/activate` on macOS or Linux, or `.\.venv\Scripts\Activate.ps1` in PowerShell.

```sh
python -m pip install -e .
glanceslice doctor
glanceslice transcript "path/to/workspace" "path/to/session.jsonl"
```

The transcript command accepts supported Claude Code and Codex JSONL or Markdown transcripts. If you only have the code, run `glanceslice auto "path/to/workspace"` to start with a workspace snapshot.

Use the snapshot ID printed by either command. Replace `ANCHOR_ID` with the ID of a result you want to inspect.

```sh
glanceslice search SNAPSHOT_ID "symbol or task keyword"
glanceslice expand SNAPSHOT_ID ANCHOR_ID
glanceslice studio
```

Studio uses an HTML file from this checkout. Open **http://127.0.0.1:8765** to browse the local snapshot store. If you use a custom store, add `--store PATH` before each subcommand and use the same store throughout.

## Connect an MCP client

Run `glanceslice install-config --code-dir .` with the virtual environment active. Merge the relevant entry into your client configuration and restart the client.

| Client | Generated entry | Config file |
| --- | --- | --- |
| Claude Code | `claude_code_mcp_json` | Project `.mcp.json` |
| Codex CLI | `codex_config_toml` | `~/.codex/config.toml` |
| Cursor | `cursor_mcp_json` | Project `.cursor/mcp.json` or user `~/.cursor/mcp.json` |

Use the CLI path above for a manual handoff. Lifecycle-hook snippets are optional and depend on the client's hook format.

> If I give you a transcript path, call `glanceslice_compact_transcript` with that path and the workspace root. Keep the returned snapshot ID in the handoff notes. Search it with `glanceslice_search` and use `glanceslice_expand` to retrieve the exact text before editing. If the source is stale or missing, verify it against the live file.

## What changed in v3

- Transcript ingestion deduplicates repeated reads and uses file activity to prioritize source. The pre-compaction handler can save a snapshot when it receives a valid transcript path.
- Structured folding groups repeated log patterns and moves shared JSON field names into a table header. The renderer can distinguish similar digits and highlight bracket pairs.
- Snapshot safeguards skip recognized sensitive files and redact values matching supported credential patterns before storage and rendering. Treat snapshot stores containing private source or transcripts as private.
- `glanceslice doctor` checks the environment, fonts, and store. `glanceslice gc` prunes old snapshots and unreferenced blobs.

## Folding benchmark

| Generated fixture | Original text | Folded text |
| --- | ---: | ---: |
| 144-line router log | 7,266 tokens | 3,289 tokens |
| JSON with 24 records | 1,025 tokens | 422 tokens |

The log reconstructed byte for byte with its template metadata. The folded log count excludes that separate metadata. These counts measure fixture text. Full-session token use and task completion still need a matched agent run.

See the [GlanceSlice v2 release](https://github.com/mashrikain/glanceslice/releases/tag/v0.2.0) for the earlier workspace benchmark and snapshot-search workflow.
