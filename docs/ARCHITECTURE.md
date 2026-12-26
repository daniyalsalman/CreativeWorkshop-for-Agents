# CreativeWorkshop architecture v1.1

> A toolbox of creative utilities. Anyone, person or AI agent, can build anything with it,
> from one small step to a whole production, using what others have already built.
> It's about the utilities, never the implementations.
> Open source. Fully modular. Building blocks all the way down.

**Status:** baseline for implementation · v1.1 · 2026-12-18

---

## At a glance

- **Everything is a building block.** A block has typed inputs and typed outputs. Blocks
  connect when types match. Connected blocks form a new block.
- **Three separate things:** *capabilities* (what can be done), *providers* (outside tools,
  integrated once), *bindings* (which provider does which capability).
- **Recipes are YAML, not code.** Chain blocks like LINQ (`- background.remove`,
  `- enhance.upscale`); the machines do the rest. A recipe is a block too, so recipes nest.
- **A pyramid that grows.** Atoms → techniques → tasks → productions. High-level blocks are built
  from lower ones, and improvements at the bottom flow up to every block above.
- **Zero coupling.** Every part is a machine with a versioned contract. Machines know only
  contracts, never each other. Delete any machine and the rest keeps working.
- **Five verbs everywhere:** `search · describe · plan · run · inspect`, the same in the
  CLI, the SDK and the agent (MCP) interface.
- **Every tool runs in its own isolated environment.** No shared dependency tree, so no
  conflicts at any scale.
- **Utility first, coverage over duplicates.** People ask for *what* to do, never *which tool*.
  Each utility has one implementation; a new tool is added only for utilities nobody covers yet.

---

# Part I: Principles

## 1. The founding rule: everything is a machine

The system is built from **machines**. A machine:

1. **Has a contract**: declared inputs and outputs, versioned, written in `spec/`.
2. **Hides everything else**: its language, libraries and internal design are its own business.
3. **Knows no other machine**: it depends only on contracts, never on another machine's code.
4. **Can be improved, degraded, replaced or removed** without touching any other machine.

> **The deletion test.** Delete any machine's folder. The rest of the system must still
> build, start and work, with only that machine's ability gone. If not, the design is wrong.

### The seven rules

| # | Rule | In practice |
|---|---|---|
| R1 | **Depend on contracts, never on implementations.** | Machines import `spec/` only. Never another machine. |
| R2 | **Only `assembly/` names concrete machines.** | Swapping a machine = changing one line of config. |
| R3 | **Communicate through messages and data, never shared state.** | No globals, no shared tables, no reaching into another folder. |
| R4 | **No shared `utils/`.** | Shared helpers are versioned libraries in `kits/`, pinned like any third-party package, or the code is copied. A little copying beats a little coupling. |
| R5 | **Every contract has a conformance suite.** | Any implementation that passes it is a valid replacement. Replaceability is tested, not promised. |
| R6 | **Composition is data, not code.** | Recipes, assemblies, the catalog and scores are files. Code exists only inside machines. |
| R7 | **Utility first: one utility, one implementation.** | Contracts and recipes describe *what*, never which tool (CI rejects a tool name in them). If something already crops, cropping is done; a second tool for a covered utility is rejected. New tools earn their place by bringing utilities we don't have: video, 3D, audio, new operations. |

### Dependency direction (enforced in CI)

```
                  ┌─────────────────────────────┐
                  │   spec/   contracts only     │   depends on nothing
                  └──────────────▲──────────────┘
      ┌────────────┬─────────────┼─────────────┬─────────────┐
   modules/    providers/    runtimes/    interfaces/    crawlers/
      ✗ never import each other, not across groups, not within a group ✗
      └────────────┴─────────────▲─────────────┴─────────────┘
                  ┌──────────────┴──────────────┐
                  │   assembly/   composition    │   the only place that
                  └─────────────────────────────┘   names real machines
```

---

## 2. The Block pattern

There is **one design pattern**, repeated at every scale:

> **A block has typed inputs and typed outputs. Blocks connect when the types match.
> Connected blocks form a new block.**

```
        ┌───────────────────────────────┐
        │    image.background.remove    │
 ──────●│ image                   image │●──────
        │                          mask │○──────
        └───────────────────────────────┘
          ● required port   ○ optional port
```

### Six words
| Word | Meaning |
|---|---|
| **Block** | Anything with typed inputs and outputs |
| **Port** | One named, typed input or output (`image: Image`) |
| **Contract** | A block's ports and settings: *what* it does. Lives in `spec/`, or inline in a recipe that defines a new block. |
| **Implementation** | Something that fulfils a contract: *how*. A provider, a recipe, or a module. |
| **Wire** | Connects an output port to an input port of the same type |
| **Recipe** | Wired blocks, saved as YAML. It has its own ports, so **a recipe is a block**. |

### One pattern, two audiences
- **People and agents** compose **blocks**: capabilities and recipes.
- **Contributors** build **machines**: providers, modules, runtimes, interfaces, crawlers.

Both are the same idea (a contract in, a contract out, everything else hidden) at
different scales:

| Scale | Example | Ports |
|---|---|---|
| Capability | `image.background.remove` | Image → Image, mask |
| Recipe | `image.ecommerce.product-photo` | Image → Image |
| Provider | `ffmpeg` | invoke request → files |
| System machine | `router` | step + registry index → plan |
| The whole workshop | an assembly | request → results |

### Built from well-known patterns
| Pattern | Where |
|---|---|
| **Pipes and Filters** | wires between blocks |
| **Composite** | recipes are blocks and contain recipes |
| **Ports and Adapters** (hexagonal) | providers adapt upstream tools to contracts |
| **Strategy** | an implementation can be swapped for a better one without callers noticing |
| **Dependency Injection** | assembly supplies implementations; no machine picks its neighbours |

### The property that holds it together
**Wires name contracts, never implementations.** A recipe says `image.enhance.upscale@1`,
never "Real-ESRGAN". Replace, upgrade or remove a provider and every recipe still works.

---

## 3. The pyramid: blocks nest

Big blocks are made of smaller blocks, which are made of smaller blocks. The library grows
into a pyramid:

```
                         ┌───────────────────────┐
                         │  4 · Productions       │   vector.brand.kit
                     ┌───┴───────────────────────┴───┐
                     │  3 · Tasks                     │   image.ecommerce.product-photo
                 ┌───┴───────────────────────────────┴───┐
                 │  2 · Techniques                        │   image.effect.drop-shadow
             ┌───┴───────────────────────────────────────┴───┐
             │  1 · Atoms                                     │   image.filter.blur
         ┌───┴───────────────────────────────────────────────┴───┐
         │  0 · Providers: the bedrock of outside tools           │   libvips · FFmpeg · Whisper
         └───────────────────────────────────────────────────────┘
```

| Level | What it is | Examples |
|---|---|---|
| **0 · Providers** | outside tools, wrapped once; never seen in recipes | libvips, FFmpeg, rembg, Blender, Whisper, Tesseract |
| **1 · Atoms** | one operation, done by a provider | `image.geometry.resize` · `image.adjust.invert` · `image.filter.blur` · `audio.restore.denoise` · `vector.path.simplify` |
| **2 · Techniques** | a few atoms that make one named effect | `image.effect.drop-shadow` (alpha → blur → offset → composite) · `image.effect.duotone` · `audio.voice.clean` (denoise → de-ess → loudness) · `font.web.subset-kit` |
| **3 · Tasks** | a job someone needs done | `image.ecommerce.product-photo` · `video.social.vertical-clip` · `audio.podcast.master` · `document.scan.to-searchable-pdf` |
| **4 · Productions** | a whole deliverable made of tasks | `vector.brand.kit` · `audio.podcast.episode` · `image.ecommerce.catalog` · `image.product.turntable-3d` |

**Levels are a way to explain the library, not a rule.** Nobody declares a level; the
registry computes it from nesting depth. To the system, every level is just a block with
ports, run the same way.

### How the pyramid grows
- **From the bottom:** new tools bring utilities we didn't have (video trimming, speech-to-text, 3D).
- **From the top:** the community writes recipes, which become blocks for the next recipe.
- **Improvements flow upward by themselves:** replace the denoiser with a better one, and every
  block containing `audio.voice.clean`, at any level, improves without edits.
- **Blocks can sink:** `image.effect.drop-shadow` starts as a recipe of four atoms. If a tool
  later does it natively and faster, the tool **replaces** the recipe. Same contract, so no
  caller notices (§4).

### Example of a high-level block: `vector.brand.kit`
One logo in, a complete brand kit out. It is built entirely from lower blocks:
```
vector.brand.kit                                  4 · Production
├─ vector.svg.optimize                            1 · Atom
├─ vector.icon.favicon-set                        3 · Task
│  ├─ vector.render.rasterize  (×5 sizes)         1
│  └─ image.format.pack-ico                       1
├─ vector.icon.app-icon-set                       3 · Task   (iOS + Android sizes)
├─ vector.social.avatar-set                       3 · Task
├─ image.analyze.palette                          1 · Atom
└─ design.brand.guide-sheet                       3 · Task
   ├─ design.typeset.text                         1
   ├─ design.layout.grid                          1
   └─ document.render.pdf                         1
```
```yaml
# recipes/vector/brand/kit.yaml
recipe: vector.brand.kit
version: 1.0.0
summary: One logo in, a complete brand kit out.
inputs:  { logo: Vector, name: Text }
outputs:
  favicons:  $favicons.images
  app_icons: $app_icons.images
  avatars:   $avatars.images
  palette:   $palette.palette
  guide:     $guide.document
steps:
  clean:     { use: vector.svg.optimize@1,        in: { vector: $inputs.logo } }
  favicons:  { use: vector.icon.favicon-set@1,    in: { vector: $clean.vector } }
  app_icons: { use: vector.icon.app-icon-set@1,   in: { vector: $clean.vector } }
  avatars:   { use: vector.social.avatar-set@1,   in: { vector: $clean.vector } }
  preview:   { use: vector.render.rasterize@1,    in: { vector: $clean.vector }, with: { width: 512 } }
  palette:   { use: image.analyze.palette@1,      in: { image: $preview.image }, with: { colors: 5 } }
  guide:     { use: design.brand.guide-sheet@1,   in: { logo: $clean.vector, palette: $palette.palette, name: $inputs.name } }
```
Nine lines of steps produce dozens of files, because every step is itself a pyramid.

Another production, as a tree:
```
audio.podcast.episode                             4
├─ audio.voice.clean                              2
│  ├─ audio.restore.denoise                       1
│  └─ audio.master.loudness                       1
├─ video.chapters.cards                           3
│  ├─ design.card.title    ← also used in video.social.vertical-clip, video.course.lesson …
│  │  ├─ design.typeset.text                      1
│  │  └─ image.composite.place                    1
│  └─ video.frames.assemble                       1
└─ audio.transcribe.speech                        1
```

| Nesting rule | Why |
|---|---|
| **References are pinned by major version** (`audio.voice.clean@1`) | changing an inner block never breaks an outer one; `@2` is opt-in |
| **No cycles** | checked when a recipe is validated |
| **Any depth; flattened before running** | nesting is for people; the executor sees one graph, so caching, parallelism and fusion work across levels |
| **Only ports are visible** | an outer recipe can't reach inside an inner one; inner settings are adjustable only if the inner recipe exposes them |
| **Right size: an operation a person would name** | "remove background", "clean up voice". Too small (per-pixel math) is noisy and slow; too big ("make a video") can't be reused |

---

# Part II: The model

## 4. Capabilities, providers, bindings

Utilities and tools don't line up one-to-one. FFmpeg covers ~15 video operations plus audio;
Blender covers 3D, animation, rendering and video editing. And the best tool for a utility
changes over time. So the utility (the contract) is kept separate from whatever implements it:

| Concept | What it is | Example | Lives in |
|---|---|---|---|
| **Capability** | A contract: what can be done | `image.background.remove` | `spec/capabilities/` |
| **Provider** | A machine wrapping one upstream project, integrated **once** | `rembg`, `ffmpeg`, `blender` | `providers/` |
| **Binding** | A line in a provider's manifest: "I fulfil capability C" | `rembg → image.background.remove@1` | `providers/<id>/machine.yaml` |

The domain taxonomy is data in `spec/capabilities/`. Views by domain are generated.

### One namespace for every block
Capabilities and recipes share one namespace: `<domain>.<group>.<operation>`. A caller
writes `audio.voice.clean` without knowing, or caring, whether it is an atom or a recipe.

Every block has **exactly one implementation**:
- **natively**, by a tool's binding; or
- **by composition**, by a recipe of other blocks.

A recipe either defines a **new block** (its ports become the contract), or implements a contract
from `spec/` that no tool covers yet. A second implementation of a covered utility is rejected by
the registry. Replacing an implementation (a better or better-maintained tool) is a normal change;
adding a duplicate is not. A recipe can never contain the block it implements.

---

## 5. Contracts and versioning

### Every contract in the system
| Contract | Shape | Between |
|---|---|---|
| one per capability (`image.background.remove@1` …) | ports + settings | recipes / agents → providers |
| `recipe@1` | file format | people / agents → pipeline |
| `machine@1` | file format | every `machine.yaml` |
| `assembly@1` | file format | operators → the engine |
| `media-ref@1` | data | everywhere a file is passed |
| `error@1` | data | every machine → interfaces |
| `request@1` | message | interface → pipeline |
| `step@1` / `plan@1` | data | pipeline → router → executor |
| `registry-index@1` | data | registry → router, search, interfaces |
| `scores@1` | data | conformance → router |
| `policy@1` | call | router → policy |
| `store@1` | call | any machine → store |
| `runtime@1` | call | executor → runtime |
| `provider-protocol@1` | JSON-RPC | runtime → provider |
| `search@1` | call | interfaces → search |
| `catalog-entry@1` | data | crawlers → catalog |

### Versioning
- Contracts are named `<name>@<major>`.
- **Non-breaking change** (new optional field) → minor version, same `@1`.
- **Breaking change** → new major `@2`. Old and new **coexist**; `@1` is deprecated with a
  stated window, never silently removed.
- Contract changes go through an **RFC** (`docs/rfcs/`): the only high-ceremony area.
  Machine changes are ordinary PRs. *Strict at the seams, free inside.*

### Capability contract example
```yaml
# spec/capabilities/image/background/remove.yaml
capability: image.background.remove
version: 1.0.0
summary: Remove the background, leaving the subject on transparency.
inputs:
  image: { type: Image, primary: true }
outputs:
  image: { type: Image, primary: true, constraints: { alpha: true } }
  mask:  { type: Image, optional: true, constraints: { channels: 1 } }
settings:                                   # JSON Schema
  subject:      { type: string, enum: [auto, person, product, animal], default: auto }
  refine_edges: { type: boolean, default: true }
deterministic: true                         # generative blocks say false (§13)
quality_metrics: [mask_iou, edge_f1]
related: [image.segment.prompted, image.segment.alpha-matte]
examples:                                   # used for docs and conformance
  - input: fixtures/image/product-01.png
```

### Errors (`error@1`)
Every machine reports errors in one shape, so every interface can show them clearly:
```yaml
code: wire.type-mismatch
message: input "layer" expects Image, got Vector
where: image.ecommerce.product-shot › step "placed"
fix: add vector.render.rasterize before "placed", or run with --auto-convert
```

---

## 6. Taxonomy and media types

### Capability IDs
`<domain>.<group>.<operation>`, e.g. `video.timeline.trim`, `audio.separate.stems`.

**Placement rule:** a capability lives in the **home domain of its primary input's media
type**. Generation (no media input) lives in the home domain of its **output**.

IDs are names, not the discovery mechanism: `search` finds blocks by intent and by type
signature (`Image → Vector`), so placement never hides anything.

### Media types and their home domains
| Media type | Home domain | Interchange formats (what every provider must read/write) |
|---|---|---|
| `Image` | image | PNG, TIFF, EXR, with color space and bit depth |
| `LayeredImage` | image | PSD (named layers, such as a character split into parts); Illustrator `.ai` is read through `image.layers.to-psd` |
| `Video`, `ImageSequence`, `Subtitle` | video | lossless/mezzanine codec (FFV1, ProRes); numbered frames; SRT/VTT |
| `Audio` | audio | WAV, FLAC |
| `Vector` | vector | SVG |
| `Mesh`, `Scene`, `PointCloud` | 3d | glTF, USD, PLY |
| `Animation` | animation | Lottie JSON (checked only for inputs expecting Animation), `.lottie` |
| `Rig` | animation | `.rig`: a zip of `rig.json` (bones, joints, layer to bone) plus one PNG per layer |
| `Material` | material | MaterialX |
| `Document` | document | PDF |
| `Font` | font | OTF/TTF |
| `ColorProfile`, `Palette`, `LUT` | color | ICC, JSON, CUBE |
| `Text`, `Data` | none (not media; generation rule applies) | UTF-8, JSON |
| `[T]` (a list of any type) | none | used for batches (§7) |
| `HostBundle` | none | zip: a ready-to-run script plus assets for an app the person already has (`props.host`, ADR 0001) |

Probed properties (dimensions, duration, frame rate, sample rate, color space, page count …)
travel in every `media-ref`, so tools and agents can reason about files without opening them.

### Domains and groups (v1)
| Domain | Groups |
|---|---|
| `image` | format, geometry, adjust, filter, enhance, restore, segment, background, composite, generate, vectorize, compress, analyze, scientific |
| `video` | format, timeline, transform, encode, frames, audio, composite, stabilize, color, subtitle, effects, transition, enhance, generate, analyze |
| `audio` | format, edit, mix, master, restore, separate, effects, synthesize, generate, transcribe, analyze |
| `vector` | svg, path, shape, text, convert, render, generate |
| `3d` | format, mesh, uv, texture, rig, animate, render, scene, pointcloud, generate, analyze |
| `animation` | keyframe, motion-graphics, lottie, sprite, rig-2d, render |
| `document` | pdf, ocr, extract, convert, generate, render, sign |
| `font` | inspect, subset, convert, validate, instance, merge, render |
| `color` | profile, convert, palette, lut, accessibility |
| `material` | texture, pbr, convert |
| `design` | layout, typeset, template, compose |
| `media` | probe, metadata, hash, provenance (type-agnostic) |

Groups for **atoms** are curated by domain stewards. **Recipes** may introduce new groups
(`image.ecommerce`, `vector.brand`, `audio.podcast` …), reviewed by the same stewards. A group
that starts with recipes can later gain atoms when providers implement its blocks natively.

Metadata, conversion and compression are groups inside each domain. `generative-media` is a
generated view of every binding backed by a model. Scientific imaging is `image.scientific.*`.

---

# Part III: Using it

## 7. Recipes

A recipe is a YAML file. No code.

- **`steps` as a list → a chain.** Each step's primary output feeds the next step's primary input.
- **`steps` as a map → a graph.** Named steps, explicit wires, branches.

### Chain: fluent, like LINQ
A chain is the YAML form of a fluent call chain. Each list item is one `.method()`:

```
photo.Background.Remove().Enhance.Upscale(2).Geometry.Crop("1:1").Format.Convert("webp")
```
```yaml
# recipes/image/ecommerce/product-photo.yaml
recipe: image.ecommerce.product-photo
version: 1.0.0
summary: Clean e-commerce product photo, ready for the web.
input: Image
steps:
  - background.remove
  - enhance.upscale:    { scale: 2 }
  - background.replace: { color: "#FFFFFF" }
  - geometry.crop:      { aspect: "1:1", fit: subject, padding: 8% }
  - format.convert:     { format: webp, quality: 85 }
```

**Like LINQ, the type flowing through decides which blocks are available.** In a chain, a step
can leave out its domain: `background.remove` means *"`background.remove` in the domain of
the current type"*. When a step changes the type, the next short name resolves in the new domain:

```yaml
input: Image
steps:
  - background.remove                    # image.background.remove     Image  → Image
  - vectorize.trace                      # image.vectorize.trace       Image  → Vector
  - path.simplify: { tolerance: 0.5 }    # vector.path.simplify        Vector → Vector
  - svg.optimize                         # vector.svg.optimize         Vector → Vector
```
Full IDs (`image.background.remove`) are always allowed. A short name that doesn't exist for
the current type is an error that lists what does.

**High-level blocks chain the same way as atoms**, because they share one namespace:
```yaml
input: [Image]                           # a whole folder of photos
steps:
  - ecommerce.product-photo              # a level-3 task, used like any atom
  - geometry.resize: { width: 1200 }
```

The LINQ parallels go further:
| LINQ | CreativeWorkshop |
|---|---|
| fluent operators | chain steps |
| operators built from other operators | recipes built from blocks |
| the element type decides the available operators | the current media type decides short names |
| `Select` changes the element type | a step like `vectorize.trace` changes Image to Vector |
| deferred execution: nothing runs until you enumerate | nothing runs until `run`; `plan` shows what will happen |
| the query provider optimises execution | the router plans the run and fuses steps |

In a chain you only write `name: value`. The contract already knows which names are settings
and which are ports; a file path or `$inputs.name` given to a port becomes a wire.

### Graph (branches, several inputs)
```yaml
# recipes/image/ecommerce/product-shot.yaml
recipe: image.ecommerce.product-shot
version: 1.0.0
inputs:  { photo: Image, background: Image }
outputs: { result: { type: Image, from: $final } }
steps:
  cutout: { use: image.background.remove@1, in: { image: $inputs.photo } }
  bigger: { use: image.enhance.upscale@1,    in: { image: $cutout.image },  with: { scale: 2 } }
  placed: { use: image.composite.place@1,    in: { base: $inputs.background, layer: $bigger.image } }
  final:  { use: image.format.convert@1,     in: { image: $placed.image },  with: { format: webp } }
```
Every step reads like a sentence: **use** a block, feed it **in**puts, run it **with** settings.
`in: $step` is short for "the main input". A graph can return several files; the first output is the main one.

**Working today:** graphs with one input and any number of outputs, nested to any depth, such as
`video.social.post-kit`. **Next:** several inputs, `cw expand` (a chain written out as a graph), and
running independent branches at the same time. See [ADR 0002](adr/0002-one-file-in-several-out.md).

### Batches
- In a chain, declare `input: [Image]` and the whole chain runs once per item.
- In a graph, use `map:` instead of `in:` for the port that receives a list.

### Cross-domain
Wires check **types**, never domains or tools. One recipe can mix any domains:
```yaml
# recipes/video/social/vertical-clip.yaml
recipe: video.social.vertical-clip
version: 1.0.0
inputs:  { talk: Video, logo: Vector }
outputs: { clip: { type: Video, from: $final } }
steps:
  clip:    { use: video.timeline.trim@1,     in: { video: $inputs.talk },  with: { start: "12:05", end: "13:05" } }
  voice:   { use: video.audio.extract@1,     in: { video: $clip.video } }
  clean:   { use: audio.voice.clean@1, in: { audio: $voice.audio } }
  words:   { use: audio.transcribe.speech@1, in: { audio: $clean.audio } }
  badge:   { use: vector.render.rasterize@1, in: { vector: $inputs.logo }, with: { width: 256 } }
  framed:  { use: video.transform.reframe@1, in: { video: $clip.video },   with: { aspect: "9:16" } }
  branded: { use: video.composite.overlay@1, in: { video: $framed.video, image: $badge.image } }
  voiced:  { use: video.audio.replace@1,     in: { video: $branded.video, audio: $clean.audio } }
  final:   { use: video.subtitle.burn@1,     in: { video: $voiced.video, subtitles: $words.subtitles } }
```
Five domains, a nested recipe, several upstream projects, none of which knows the others
exist. The audio, logo and reframe branches run in parallel.

### Recipe rules
| Rule | Why |
|---|---|
| **IDs come from the path** (`recipes/image/ecommerce/product-photo.yaml` → `image.ecommerce.product-photo`) | one name, nothing to keep in sync; the linter checks the `recipe:` header matches |
| **Recipes are blocks** | listed in the registry next to capabilities; usable as steps anywhere |
| **No if/else or loops** | decisions belong to the agent or host program; recipes stay pure data, easy to read, diff and review |
| **Type-checked before running** | mistakes appear while writing, not 40 minutes into a render |
| **Converters are suggested, never silent** | a mismatch proposes a converter block; it's inserted only with `--auto-convert`, and always shown in the plan |

---

## 8. Five verbs, every surface

| Verb | Does |
|---|---|
| `search` | find blocks by intent or type signature |
| `describe` | ports, settings, providers, examples of one block |
| `plan` | dry run: the chosen providers, licenses, cache hits and estimated time |
| `run` | run a capability, a recipe file, or an inline recipe |
| `inspect` | probed properties and a preview of any output |

The same five verbs appear in every interface. Each interface is a separate machine.

**CLI**
```bash
cw search "remove background"
cw run image.background.remove shoe.jpg -o cutout.png
cw run recipes/image/ecommerce/product-photo.yaml photos/*.jpg -o out/
cw run image.background.remove shoe.jpg | cw run image.enhance.upscale --scale 2 -o big.png
```
Pipes pass references, not bytes, so chains are cheap and cached.
Contributor and operator commands sit beside them: `cw add`, `cw remove` (install providers),
`cw new` (scaffold a machine), `cw expand`, `cw validate`.

*Status:* the CLI has `search`, `describe`, `plan`, `run`, `inspect` and `add`. `cw remove`,
`cw new`, `cw expand`, piping one `cw run` into another, `--auto-convert` and the SDK below are
not built yet. To validate, run `.venv/bin/python tools/validate.py`.

**Python / TypeScript SDK**: generated from `spec/`, always complete and typed
```python
import creative_workshop as cw

cw.run("recipes/image/ecommerce/product-photo.yaml", "shoe.jpg").save("shoe.webp")

(cw.open("shoe.jpg")
   .background.remove()
   .enhance.upscale(scale=2)
   .format.convert(format="webp")
   .save("shoe.webp"))
```

**MCP for agents**: five tools, one per verb, instead of thousands. Agents either run blocks
one at a time, using `inspect` to look at each result, or write a recipe and `run` it.
Previews (contact sheets for video, spectrograms for audio, turntables for 3D, page thumbnails
for documents) let multimodal agents check their own work.

*Status:* implemented as `interfaces/interface-mcp` (stdio, no extra dependencies). An assembly
selects it with one line, `interface: interface-mcp`, see `assembly/mcp.yaml`; `bin/cw-mcp`
launches it. Previews are not built yet. Outputs are confined to a workspace folder
(`CW_WORKSPACE`), and failures are returned as `error@1` with `isError: true`.

**Canvas (later)**: an optional interface machine, a visual node editor that draws blocks like
§2 and saves to the same YAML. Built on an existing open-source node-editor library.

**The YAML recipe is the single source of truth** for all of them.

---

## 9. Design principles: intuitive and beautiful

| Principle | In practice |
|---|---|
| **One shape everywhere** | every folder, manifest, block and recipe looks alike |
| **Names read like sentences** | `image.background.remove`; `use / in / with`; no abbreviations |
| **Simple things are one line** | sensible defaults; zero config for the first run |
| **Complex things are possible** | every default can be overridden; constraints for licensing, offline, hardware |
| **Tools are invisible** | output shows utilities only; `--explain` reveals the tool, version and license for anyone curious |
| **Symmetry** | a capability and a recipe are searched, planned, run and inspected the same way |
| **Errors that teach** | every error (`error@1`) says what, where, and the fix |
| **Everything is visible** | plans before running, previews after |
| **Consistency is enforced** | naming and manifest linters in CI, not style guides people forget |
| **Docs are generated** | every block gets a page from its contract: ports, settings, before/after images |

```
$ cw plan recipes/image/ecommerce/product-photo.yaml shoe.jpg
image.ecommerce.product-photo@1                         shoe.jpg → shoe.webp
├─ 1  image.background.remove@1                         cached
├─ 2  image.enhance.upscale@1      scale=2              gpu · ~4s
├─ 3  image.background.replace@1   color=#FFFFFF        ┐
├─ 4  image.geometry.crop@1        aspect=1:1           │ fused · ~0.2s
└─ 5  image.format.convert@1       format=webp          ┘
```
```
✗ wire.type-mismatch   image.ecommerce.product-shot › step "placed"
  input "layer" expects Image, got Vector
  fix: add vector.render.rasterize before "placed", or run with --auto-convert
```

---

# Part IV: Inside

## 10. The machines

```
 person / agent
      │ request@1
 [interface]  cli · mcp · sdk · http · canvas
      │ request@1
 [pipeline]   expand → validate → flatten → one step at a time
      │ step@1                       ▲ registry-index@1
 [router] ◄── scores@1 [conformance] │
      │   ◄── policy@1 [policy]      [registry] ◄── spec/ + machine.yaml files
      │ plan@1
 [executor] ◄──► [store]   media-ref@1
      │ runtime@1
 [runtime]    container · venv · wasm · native · remote
      │ provider-protocol@1
 [provider]   ffmpeg · libvips · rembg · blender · …

 Beside the request path:  [search] · [previews] · [crawlers] ──► catalog/ (data)
```

| Machine | Input → Output | Required? |
|---|---|---|
| **interface** (≥1) | outside call → `request` | yes |
| **pipeline** | `request` → steps; collects results | yes (every run is a recipe, a single call is a one-step recipe) |
| **registry** | `spec/` + manifests → `registry-index` | yes |
| **router** | step + index (+ scores, policy) → `plan` with fallbacks | yes |
| **executor** | `plan` → outputs + provenance | yes |
| **store** | files → `media-ref` (content-addressed) | yes |
| **runtime** (≥1) | invoke → provider process lifecycle | yes |
| **policy** | binding + profile → allow / deny + reason | optional (absent: allow all) |
| **conformance** | provider + suites → `scores` | optional (absent: default order) |
| **search** | intent → ranked blocks | optional (absent: keyword and type lookup from the index) |
| **previews** | `media-ref` → preview image | optional (absent: metadata only) |
| **crawlers** | a source → catalog entries | optional (never in the request path) |
| **providers** | invoke → output files | each optional (removing one removes its bindings) |

**Graceful degradation is designed in.** An optional machine missing → less ability, nothing
broken. A provider crashing → the router falls back to the next binding. No GPU runtime → GPU
bindings are filtered out.

### Machine manifest (`machine@1`, one shape for every machine)
```yaml
# modules/router-scored/machine.yaml
machine: router-scored
kind: module              # module | provider | runtime | interface | crawler | kit
implements: router@1
requires: [policy@1?]     # contracts injected by assembly; "?" = optional
reads: [registry-index@1, scores@1?]
version: 0.3.0            # its own semver, independent of every other machine
license: Apache-2.0
status: experimental      # experimental | stable | certified | deprecated
maintainers: ["@handle"]
```

### Assembly (`assembly@1`): the only place that names machines
```yaml
# assembly/default.yaml
interfaces: [interface-cli, interface-mcp]
pipeline:   pipeline-dag
registry:   registry-files
router:     router-scored          # swap for router-simple; nothing else changes
executor:   executor-local
store:      store-cas-fs
runtimes:   [runtime-container, runtime-venv, runtime-native]
policy:     policy-license-profiles
search:     search-basic
previews:   previews-basic
providers:  auto                   # every providers/*/machine.yaml found
```
Different deployments are different assembly files built from the same machines:
`minimal.yaml`, `offline.yaml`, `gpu-server.yaml`, `render-farm.yaml`.

---

## 11. Repository layout

```
creative-workshop/
├── spec/                    CONTRACTS: the only shared dependency
│   ├── capabilities/        one YAML per capability, by domain/group
│   ├── machines/            router@1, store@1, runtime@1 …
│   ├── media-types/         Image, Video, Audio, Mesh … with interchange formats
│   ├── formats/             recipe@1, machine@1, assembly@1, catalog-entry@1, error@1
│   └── provider-protocol/   the JSON-RPC protocol
│
├── modules/                 system machines: pipeline-dag/ router-scored/ registry-files/
│                            executor-local/ store-cas-fs/ policy-license-profiles/ search-basic/ previews-basic/
├── runtimes/                runtime-container/ runtime-venv/ runtime-wasm/ runtime-native/ runtime-remote/
├── providers/               one folder per upstream project, flat: ffmpeg/ libvips/ rembg/ blender/ …
├── interfaces/              interface-cli/ interface-mcp/ interface-http/ sdk-python/ sdk-ts/
├── crawlers/                crawler-github/ crawler-pypi/ crawler-npm/ crawler-huggingface/ …
├── kits/                    optional versioned helper libraries (e.g. adapter-kit-python)
│
├── assembly/                default.yaml, minimal.yaml, offline.yaml …
├── recipes/                 DATA: recipes by domain
├── catalog/                 DATA: every project found, integrated or not
├── conformance/             suites per contract and per capability; CC0 fixtures
├── tools/                   repo tooling: scaffold, lint, dependency check
└── docs/                    ARCHITECTURE.md · adr/ · rfcs/ · guides/
```

**Every machine folder has the same shape:**
```
<machine>/
├── machine.yaml
├── src/          any language
├── tests/        must pass in isolation
├── README.md
├── CHANGELOG.md
└── LICENSE       only if it differs from the repo default
```
Add = add a folder. Remove = delete a folder. Learn one folder and you know them all.

---

## 12. Providers

### Manifest
```yaml
# providers/ffmpeg/machine.yaml
machine: ffmpeg
kind: provider
implements: provider-protocol@1
upstream:
  repo: https://github.com/FFmpeg/FFmpeg
  version: "7.1"
  license: LGPL-2.1-or-later
  forms: [cli, library]          # application | cli | library | engine | model | service | plugin
integration: cli                 # cli | library | scripting-api | service | plugin
runtime:
  image: ghcr.io/creative-workshop/ffmpeg:7.1@sha256:…
  gpu: optional
  network: none                  # or an explicit allow-list
fusable: true                    # accepts a chain of its own steps in one invoke
bindings:
  - video.timeline.trim@1
  - video.transform.rotate@1
  - video.encode.transcode@1
  - video.frames.extract@1
  - audio.format.convert@1
version: 0.1.0
status: experimental
maintainers: ["@handle"]
```

### Provider protocol (`provider-protocol@1`)
A provider is a process, in any language, speaking **JSON-RPC 2.0 over stdio**:

| Method | Purpose |
|---|---|
| `describe` | version, bindings, dependency health |
| `invoke` | run one step, or a chain of steps if `fusable` |
| `progress` | notification for long jobs |
| `cancel` | stop a job |

Files never travel over the wire: inputs and outputs are paths in a mounted workspace plus
their `media-ref`s. Process isolation is what makes providers independent: one can crash, leak
memory or need conflicting library versions, and nothing else is affected.

### Integration modes: how complete applications fit
| Mode | Examples |
|---|---|
| `cli` | FFmpeg, SoX, ImageMagick, potrace, Ghostscript |
| `library` | libvips, Pillow, OpenCV, PyMuPDF, fontTools, trimesh |
| `scripting-api` | Blender (bpy), Inkscape (actions), GIMP (batch), LibreOffice (UNO), Krita (Python) |
| `service` | ComfyUI, InvokeAI, model servers |
| `plugin` | runs inside a host application; the adapter drives the host |

Software with no automation surface stays in the catalog as `not-automatable`.

---

## 13. Execution

**Store.** Content-addressed (sha256). Every file is a `media-ref`. The workspace uses hardlinks,
never copies.

**Cache key** = capability@version + provider@version + settings + input hashes + seed.
Upgrading a provider never returns stale results.

**Determinism.** Generative blocks declare `deterministic: false`. They take a `seed`; if none is
given, the seed used is recorded, so any result can be reproduced.

**Interchange.** Providers read and write their media type's interchange formats (§6). When two
neighbours prefer different formats, the executor converts between them, so providers never
need to know about each other. Color space, bit depth, frame rate and sample rate are carried
along, so quality isn't silently lost.

**Step fusion.** Consecutive steps on the same `fusable` provider are sent as one `invoke`
(e.g. trim → reframe → overlay in one FFmpeg call). Recipes stay decoupled; runs stay fast.

**Runtimes** (each a separate machine)
| Runtime | Use |
|---|---|
| `container` | default: one OCI image per provider, pinned by digest |
| `venv` | pure-Python providers (uv-managed) |
| `wasm` | light, safe tools (resvg, some codecs) |
| `native` | tools already installed, when the user allows it |
| `remote` | GPU workers, model servers, render farms |

macOS containers have no Metal GPU access, so model providers on a Mac use `native` or `remote`.

**Sandbox** (part of `runtime@1`). No network unless the manifest allow-lists it; CPU, memory
and time limits; read-only inputs; write-only output folder.

**Models.** Weights are pinned by hash with their own license record and fetched lazily.
`safetensors` or ONNX only; no pickle files.

---

## 14. Router

For each step: find the block's implementation → ask policy (if present) → check a runtime
can run it → emit a plan → explain it on request (`--explain`).

When nothing covers a utility yet, the router says so plainly (`router.no-implementation`),
and that gap becomes the next thing to research and add.

**Constraints** a request can carry: `license_profile`, `offline`, `gpu`, `max_seconds`.

---

# Part V: Ecosystem

## 15. Catalog and discovery

The catalog is **data**: every project ever found, integrated or not, including rejected
ones with the reason. Finding is cheap; integrating is expensive. They are separate systems.

```yaml
# catalog/projects/github.com/danielgatis/rembg.yaml
source: github.com/danielgatis/rembg
discovered: 2026-12-18
via: [github-topic:background-removal, pypi:rembg]
language: python
license: MIT
forms: [cli, library]
activity: { last_commit: …, last_release: …, stars: … }
claims: [image.background.remove]
status: triaged
notes: …
```

```
discovered → triaged → evaluated → integrated → certified
                 ↘ rejected (reason kept)           ↘ deprecated → archived
```

| Status | Meaning |
|---|---|
| discovered | found by a crawler |
| triaged | license known; claims mapped to capabilities; not a duplicate, fork or abandoned |
| evaluated | builds and runs on fixtures; quality noted |
| integrated | has a provider machine; passes smoke tests |
| certified | passes the capability conformance suites; has scores |

**Sources**, one crawler machine each: GitHub (topics and search), awesome-lists, PyPI, npm,
crates.io, vcpkg/Conan, Hugging Face, Papers with Code, and Debian/Homebrew/nixpkgs indexes
(the best map of mature command-line tools). Discovery runs continuously.

---

## 16. Open source and governance

**Ownership.** `CODEOWNERS` per machine folder; machine maintainers merge within their folder.
Domain stewards own `spec/` for their domain.

**Independent lifecycles.** Every machine has its own version, changelog, status and release.
A broken experimental provider never blocks anything else.

**CI, per changed machine only**
1. Manifest validates against `machine@1`.
2. **Dependency check:** nothing imported from another machine's folder (fails the build).
3. Its own tests pass in isolation.
4. Conformance suites pass for everything it implements.
5. License and security scan: SBOM, CVEs, pinned digests.
6. Naming lint.

**Contributing.** Create the folder by following
[Wrapping any repository as a provider](guides/adding-a-provider.md).
A contributor never needs to understand the rest of the system.

**Licensing**
- Spec, modules, interfaces, SDKs: **Apache-2.0**.
- Providers keep their upstream licenses. Copyleft (GPL/AGPL) tools are only called across a
  process boundary, never linked.
- Model licenses are tracked. The router enforces profiles: `permissive`, `commercial-ok`,
  `any-oss`, `research`.
- Upstream code is referenced and pinned by default. It's vendored only when upstream is dead,
  with a provenance record of what was copied, from where, at which commit.

**Provenance.** Every output records machine IDs, versions, settings and input hashes.
Generative outputs can be C2PA-signed.

---

## 17. Scale

Very large single repositories already work: **nixpkgs** (over 100,000 packages),
**Homebrew**, **DefinitelyTyped** (thousands of independently owned packages). They share this
design's properties: one folder per unit, one manifest shape, per-unit owners, CI that checks
only what changed.

| Pressure | Answer |
|---|---|
| Thousands of providers | flat folders, sharded by prefix when needed (`providers/ff/ffmpeg/`); CI tests only affected machines |
| Dependency conflicts | every provider has its own environment; there is **no shared dependency tree** |
| Repository weight | git holds only text; images, weights and large fixtures live in registries, pinned by hash |
| Install size | `cw add ffmpeg rembg` installs only what you ask for, lazily |
| Thousands of contributors | each PR touches one folder; per-machine owners; bots for triage and owner-approved merges |
| Tens of thousands of blocks | five agent tools; intent and type search; generated docs |
| Taxonomy sprawl | `spec/` is the one curated area: domain stewards, RFCs, aliases instead of renames |
| Quality diluted by quantity | `experimental → stable → certified`; default assemblies use certified providers only |
| Abandoned upstreams | crawlers re-check health; failing conformance → automatic deprecation and router demotion |
| Big workloads | same contracts, different machines: `executor-distributed`, `store-s3`, `runtime-remote` |
| Registry size | compiled into one index file (e.g. SQLite) at build time |

**What stays simple at any size:** users learn six words, contributors touch one folder, agents
use five tools. Growth adds **blocks**, never **concepts**.

---

## 18. Risks

| Risk | Mitigation |
|---|---|
| A badly designed v1 contract is expensive to change | RFC review; `@2` coexists with `@1`; start with few, well-studied contracts |
| Passing files between processes costs speed | step fusion, hardlinked workspace, warm runtime pools; streaming later if needed |
| One container per provider costs disk and startup time | shared base layers; `venv`/`wasm`/`native` where safe; lazy pulls |
| Curating `spec/` is ongoing work | the one place governance effort goes; everything else is self-service |
| Interchange formats can lose information | lossless defaults; properties carried in `media-ref`; conformance checks round-trips |

---

# Part VI: Plan

## 19. Build order

| Phase | Output |
|---|---|
| 1. **Research** ← *next* | catalog populated per domain; candidate providers ranked per capability; taxonomy validated against what really exists |
| 2. Spec | formats, machine contracts, media types, first capabilities, provider protocol, CI dependency check |
| 3. Walking skeleton | required machines + CLI + MCP + three providers (FFmpeg, libvips, rembg) + first recipes |
| 4. Quality | conformance suites, fixtures, scores, previews |
| 5. Breadth | providers domain by domain, in research-ranked order |
| 6. Continuous | crawlers, re-evaluation, deprecation, the canvas |

## 20. Decisions

**Taken**
| Decision | Choice |
|---|---|
| Organizing model | capabilities / providers / bindings |
| Coupling | machines depend on contracts only; assembly wires them |
| Composition | YAML recipes; chains and graphs; recipes are blocks |
| Generative AI | lives in its domains; `generative-media` is a view |
| Coverage | one implementation per utility; new tools only for uncovered utilities; the catalog records what each candidate would add |
| Applications | included through integration modes |

**Proposed defaults** (stand unless changed)
| Decision | Default | Reason |
|---|---|---|
| Language for `modules/` | Python | the media and AI ecosystem lives there; contracts keep every module rewritable |
| Default runtime | containers; native/remote for GPU on macOS | reproducible and isolated |
| Repository shape | monorepo, boundaries enforced by CI | easy to discover and contribute; any machine can move out later |
| Project license | Apache-2.0 | patent grant; friendly to companies and contributors |
| CLI name | `cw` | short; matches the project |

---

# Appendices

## A. Changes from the original proposal

| Original | Now | Reason |
|---|---|---|
| Code in operation folders (`video/trimming/`) | capabilities as data; providers flat | many-to-many; avoids duplication and coupling |
| `utils/` in every folder | banned; `kits/` are versioned libraries | `utils/` is where coupling grows |
| `tools/ libraries/ engines/ models/` subfolders | `forms` field in the manifest | same information, no forced placement |
| `language-packs/` | removed | machines talk through protocols; language is internal |
| One `core/` package | separate machines in `modules/` | a monolithic core can't be replaced piece by piece |
| `catalog.yaml` per category | one `catalog/`, views generated | one source of truth |
| `metadata/`, `conversion/`, `compression/`, `file-formats/` domains | groups inside every domain, plus `media.*` | they apply to every media type |
| `generative-media/` domain | a generated view | AI and classical tools fulfil the same capabilities |

## B. Glossary

| Term | Meaning |
|---|---|
| **Block** | anything with typed inputs and outputs: a capability or a recipe |
| **Port** | one named, typed input or output |
| **Contract** | the versioned description of a block's or machine's inputs and outputs |
| **Implementation** | something that fulfils a contract |
| **Wire** | a connection from an output port to an input port of the same type |
| **Recipe** | wired blocks saved as YAML; itself a block, in the same namespace as capabilities |
| **Capability** | a block contract in `spec/capabilities/`; implemented by providers (natively) or recipes (by composition) |
| **Atom** | a block implemented directly by a provider: pyramid level 1 |
| **Short name** | a block name without its domain (`background.remove`), resolved from the type flowing through a chain |
| **Provider** | a machine wrapping one upstream project |
| **Binding** | a provider's declaration that it fulfils a capability |
| **Machine** | a unit of code with a contract: module, provider, runtime, interface, crawler or kit |
| **Assembly** | a config file choosing which machines make up a running system |
| **Media type** | the type of a port (`Image`, `Video` …) with its interchange formats |
| **media-ref** | a content-addressed reference to a file, with probed properties |
| **Catalog** | data about every upstream project found, integrated or not |
