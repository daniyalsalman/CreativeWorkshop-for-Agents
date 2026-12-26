# interface-mcp

CreativeWorkshop for AI agents, over the [Model Context Protocol](https://modelcontextprotocol.io).
The same five verbs as the `cw` command, as five tools:

| Tool | Does |
| :--- | :--- |
| `search` | find utilities by words or by type (`in_type`, `out_type`) |
| `describe` | what a utility does, its ports, every setting with limits and defaults |
| `plan` | what will happen, and what is already cached, without running anything |
| `run` | run a utility or a recipe file on one or more files |
| `inspect` | properties of an image, SVG, audio recording, video or PDF |

An agent never needs to know a tool by name. It searches for what it wants done, reads the
contract, plans, and runs. Every error comes back as `error@1` (`code`, `message`, `where`,
`fix`) with `isError: true`, so the agent can read the fix and try again.

## Use it

**Claude Desktop:** download `creative-workshop.mcpb` from the
[latest release](https://github.com/imagine-art/CreativeWorkshop-for-Agents/releases/latest) and open it.

### Claude Code and Codex

Run these commands from the project where you keep your media. If you already have
CreativeWorkshop, set the path to that checkout and skip the clone. Let the first
search finish before adding the server so the client doesn't time out during setup.

#### macOS and Linux

```bash
CW_ROOT="$HOME/.creative-workshop"
if [ ! -d "$CW_ROOT" ]; then
  git clone --depth 1 https://github.com/imagine-art/CreativeWorkshop-for-Agents "$CW_ROOT"
fi
"$CW_ROOT/bin/cw" search "resize"
```

In the same shell, run the line for each client you use.

```bash
claude mcp add creative-workshop -- "$CW_ROOT/bin/cw-mcp"
codex mcp add creative-workshop -- "$CW_ROOT/bin/cw-mcp"
```

#### Windows PowerShell

```powershell
$cwRoot = Join-Path $HOME '.creative-workshop'
if (-not (Test-Path -LiteralPath $cwRoot)) {
  git clone --depth 1 https://github.com/imagine-art/CreativeWorkshop-for-Agents $cwRoot
}
& "$cwRoot\bin\cw.cmd" search "resize"
```

In the same PowerShell window, run the line for each client you use.

```powershell
claude mcp add creative-workshop -- cmd.exe /d /c "$cwRoot\bin\cw-mcp.cmd"
codex mcp add creative-workshop -- cmd.exe /d /c "$cwRoot\bin\cw-mcp.cmd"
```

Check the connection with `claude mcp list` or `codex mcp list`. Start a new session
in your project and ask the client to find tools for resizing an image.

#### First use on a slow connection

The first call to a tool downloads its dependencies. To finish that download outside
the client's time limit, run the relevant setup command in the same shell. These
commands leave your media untouched.

| Task | macOS and Linux | Windows PowerShell |
| :--- | :--- | :--- |
| Sample avatar and photo resizing | `"$CW_ROOT/bin/cw" add pillow` | `& "$cwRoot\bin\cw.cmd" add pillow` |
| Inspect audio, video or PDFs | `"$CW_ROOT/bin/cw" add piexif` | `& "$cwRoot\bin\cw.cmd" add piexif` |

For other utilities, use `describe <id> --explain` to find the tool name for `add`.

### Other MCP clients

Point your client at the launcher with an absolute path. Use `CW_WORKSPACE` to set a
specific folder if the client starts the server outside your project.

macOS / Linux:

```json
{
  "mcpServers": {
    "creative-workshop": {
      "command": "/path/to/CreativeWorkshop-for-Agents/bin/cw-mcp",
      "env": { "CW_WORKSPACE": "/path/to/your/project" }
    }
  }
}
```

Windows:

```json
{
  "mcpServers": {
    "creative-workshop": {
      "command": "C:\\path\\to\\CreativeWorkshop-for-Agents\\bin\\cw-mcp.cmd",
      "env": { "CW_WORKSPACE": "C:\\path\\to\\your\\project" }
    }
  }
}
```

## Safety

- **Metadata.** Audio, video and PDF inspection omits embedded tags. Use `media.metadata.read` to retrieve them explicitly.

- **Workspace.** Relative paths start in `CW_WORKSPACE` (default: the folder the server was
  started in). Results are written to `output_dir` (default `cw-out`), and a path that leaves the
  workspace is refused with `output.outside-workspace`. Existing files are preserved by
  numbering new outputs when names collide. Inputs and recipe files can be read outside the workspace.
- **Clean protocol.** Only protocol messages go to stdout. Everything else goes to stderr.
- **Same sandbox as `cw`.** Each tool runs in its own environment. Network blocking for
  `network: none` requires macOS with `sandbox-exec` available.
- **Tools stay invisible.** Results name utilities, not tools. Pass `explain: true` to also see
  which tool did each step, its version and licence.

## Try it by hand

In the macOS or Linux shell where you set `CW_ROOT`, send a search request over stdio.

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"query":"blur"}}}' \
  | "$CW_ROOT/bin/cw-mcp"
```

## Notes for maintainers

- It is a normal machine: it implements `interface@1` and is chosen in `assembly/mcp.yaml`.
  No engine file changed. `assembly/default.yaml` and the `cw` command are untouched.
- Standard library only. The CLI's small helpers are copied, not imported (rule R4).
- Tests: `tests/test_mcp.py`, including a scripted stdio session against the real server.
