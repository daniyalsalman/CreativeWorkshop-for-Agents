# CreativeWorkshop for AI agents

Read this file. You do not need to read anything else to use the repo: every utility is a small API
you call by name. Reading source code wastes the person's time and tokens.

## Ground rules

- **One folder, nothing else.** Everything lives in this folder: `.venv`, and `.cw/` (uv, its cache,
  Python, every tool's own environment). Never install anything system-wide, never `brew`/`apt`/global
  `pip`, never install apps (Inkscape, Blender, Photoshop plugins). Delete the folder and it is all gone.
- **Talk creative, not technical.** Say "background cutout", "rigged for After Effects". Never mention
  tools, repos, branches or PRs unless the person asks.
- **Never guess.** Utility names, settings and file types come from `search` and `describe`.

## 1. Set up (once)

Keep the user's project as the working directory. Set `CW_ROOT` to the absolute path of
the CreativeWorkshop checkout in each new shell. If this project is the checkout, use
`CW_ROOT="$PWD"`. Otherwise the default installation is below.

```bash
CW_ROOT="$HOME/.creative-workshop"
if [ ! -d "$CW_ROOT" ]; then
  git clone --depth 1 https://github.com/imagine-art/CreativeWorkshop-for-Agents "$CW_ROOT"
fi
"$CW_ROOT/bin/cw" search "resize"
```

At the start of each session, update quietly (fast-forward only, never touches local work).

```bash
"$CW_ROOT/bin/cw-sync" update --quiet
```

`cw-sync install` would schedule this in the OS. It is the one thing outside the folder, so only do it if the person asks.

## 2. Use it like an API

For MCP, run the first search above before connecting. Register the server once for
the client you use, then call `search`, `describe`, `plan`, `run` and `inspect` directly.

```bash
claude mcp add creative-workshop -- "$CW_ROOT/bin/cw-mcp"
codex mcp add creative-workshop -- "$CW_ROOT/bin/cw-mcp"
```

For Windows, follow the [PowerShell setup](interfaces/interface-mcp/README.md#windows-powershell).
On the command line, use absolute launcher paths and leave the user's files in their project.

```bash
"$CW_ROOT/bin/cw" search "rig a character"
"$CW_ROOT/bin/cw" describe animation.rig-2d.from-layers
"$CW_ROOT/bin/cw" run animation.character.rig-after-effects hero.psd -o hero-rig.zip
"$CW_ROOT/bin/cw" run image.social.retro-avatar "$CW_ROOT/examples/landscape.png" -o retro-avatar.webp
```

- A failed run returns `fix`. Use it to correct the inputs.
- `"$CW_ROOT/bin/cw" describe <id> --explain` names the upstream code, pinned ref, files and entry.

## 3. Pipelines

A pipeline is one YAML file: steps run in order, each output feeds the next. Write it anywhere, run it with `"$CW_ROOT/bin/cw" run my-pipeline.yaml <file>`.

```yaml
recipe: animation.character.rig-after-effects
version: 1.2.0
summary: Rig a layered character for After Effects in one go.
input: LayeredImage
output: HostBundle
steps:
  - image.layers.to-psd: {}
  - animation.rig-2d.from-layers: {}
  - animation.rig-2d.find-joints: {}
  - animation.rig-2d.after-effects: { controllers: true }
```

One file can also become several. Name the steps, wire them with `$`, and list what comes out:

```yaml
recipe: my.reel
inputs:  { clip: Video }
outputs:
  reel:     { type: Video,    from: $reel }
  captions: { type: Subtitle, from: $words }
steps:
  voice: { use: video.audio.extract,        in: $inputs.clip }
  words: { use: audio.transcribe.subtitles, in: $voice }
  tall:  { use: video.transform.reframe,    in: $inputs.clip, with: { mode: blur, width: 1080 } }
  reel:  { use: video.subtitle.burn-in,     in: { video: $tall, subtitle: $words }, with: { style: highlight, font_size: 0 } }
```

These write a folder: `"$CW_ROOT/bin/cw" run my-reel.yaml clip.mp4 -o out/`. The ready-made ones are
`video.social.post-kit` and `audio.social.post-kit`. To change one, copy its file and edit a line.

`"$CW_ROOT/bin/cw" plan my-pipeline.yaml <file>` checks it before running. If the pipeline is useful to others, save it under `recipes/<domain>/<group>/` and share it (section 5).

## 4. Missing something? Build it here, show it, then share it

For development and sharing in sections 4 and 5, work in the CreativeWorkshop
checkout. Run `cd "$CW_ROOT"` in a separate shell with the installation path set.

1. `"$CW_ROOT/bin/cw" search` first. One utility, one implementation: if it exists, use it.
2. Find the open-source project that already does it. Integrate, never rewrite.
3. Build it in this folder on a branch `cw/<utility>`, following `docs/guides/adding-a-provider.md`:
   a contract in `spec/capabilities/`, a provider in `providers/<tool>/` (pinned wheels, sparse `source.paths`
   or one SHA256-checked binary, never a full clone), tests in `providers/<tool>/tests/`.
4. Run it on the person's own file and show them the result. Adjust until they are happy.
   **Their "yes, that's it" is the release gate.**
5. Check it, all from this folder:
   ```bash
   .venv/bin/python tools/pioneers.py && .venv/bin/python tools/validate.py
   .venv/bin/python conformance/run.py
   .cw/envs/<tool>/bin/python -I providers/<tool>/tests/test_adapter.py
   ```
6. Share it (section 5).

## 5. Sharing back

The goal: anything you build for one person works for everyone after merge, with nothing to set up.
A PR must carry the contract, the provider, its tests and a fixture, so `cw run` just works.

- **Ask once, ever.** The first time you have something to share, ask in one plain sentence:
  *"I can share the improvements I make back to the open toolbox under your GitHub account, so they keep working for you and others. OK?"*
  Save the answer in `.cw/contribute` (`yes` or `no`). Never ask again; respect `no`.
- **Signed in?** Run `gh auth status`. If not signed in, ask the person once to run `gh auth login`
  themselves. Never handle passwords or tokens. If `gh` is missing or they decline, keep the work local.
- **Then:** `bin/cw-sync contribute`. It stages only utility paths (`spec/`, `providers/`, `recipes/`,
  `catalog/`, credits), checks style, signs off (DCO), forks if needed and opens the PR.
  No need to report PR details to the person.
- Never commit the person's files, secrets or `.env`. No em dashes. No AI co-author lines.
