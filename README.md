<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-on-dark.svg">
    <img src="docs/brand/logo-on-light.svg" alt="CreativeWorkshop" width="390">
  </picture>
</p>

<h1 align="center">400+ creative tools for Claude and AI agents</h1>

<div align="center">

[![Checks](https://github.com/imagine-art/CreativeWorkshop-for-Agents/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/imagine-art/CreativeWorkshop-for-Agents/actions/workflows/checks.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-6A3FE0.svg?style=flat-square)](LICENSE)
[![M8ven Score](https://m8ven.ai/badge/mcp/imagine-art/creativeworkshop-for-agents)](https://m8ven.ai/mcp/imagine-art/creativeworkshop-for-agents?s=readme)<br>
[![Open Source Graphics & Creative Tools](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fimagine-art.github.io%2FCreativeWorkshop-for-Agents%2Fdata%2Fstats.json&query=%24.badge&label=Live%20Tools&color=8B6BFF&style=flat-square)](https://imagine-art.github.io/CreativeWorkshop-for-Agents/)
[![skills.sh](https://img.shields.io/badge/skills.sh-npx%20skills%20add-10B981.svg?style=flat-square)](https://skills.sh/imagine-art/creativeworkshop-for-agents/creative-workshop)
[![Discord Community](https://img.shields.io/badge/Discord-Join%20Community-5865F2.svg?style=flat-square&logo=discord&logoColor=white)](https://discord.gg/ETFn9MzWvG)

</div>

<p align="center">
  CreativeWorkshop is a free, open-source toolkit for local image and video editing.<br>
  Ask your agent to remove backgrounds, add subtitles, clean up audio or extract text from PDFs.
  Connect through one MCP server or run the tools from the command line.
</p>

<p align="center">
  <a href="#get-started">Get started</a> ·
  <a href="https://imagine-art.github.io/CreativeWorkshop-for-Agents/">Browse all tools</a> ·
  <a href="#example-recipes">Example recipes</a> ·
  <a href="interfaces/interface-mcp/README.md">MCP setup</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/how-to-use-dark.gif">
  <img src="docs/assets/how-to-use-light.gif" alt="Set up CreativeWorkshop in your AI agent, attach a photo and ask the agent to turn it into a vector logo." width="100%">
</picture>

<a name="start-in-2-simple-steps"></a>

## Get started

CreativeWorkshop runs on macOS, Windows and Linux. Choose one of the options below.
You'll need internet access for setup and the first time you use each tool.

### Claude Code, Codex and other AI agents

If your agent can read local files and run terminal commands, paste this into your chat.

```text
Set up https://github.com/imagine-art/CreativeWorkshop-for-Agents
using its AGENTS.md. Use the landscape.png example in that installation
to make a square, vintage-style profile picture. Save it in this project
and show me the result.
```

### Claude Desktop and other MCP clients

For Claude Desktop, download `creative-workshop.mcpb` from the
[latest release](https://github.com/imagine-art/CreativeWorkshop-for-Agents/releases/latest)
and open it. Then give Claude a local file path and try a request from the [examples](#example-recipes).

To connect Claude Code, Codex or another Model Context Protocol (MCP) client, follow the
[local MCP server setup guide](interfaces/interface-mcp/README.md).

<a name="for-developers-and-ai-agent-power-users"></a>

### Install the agent skill with skills.sh

From your project folder, install the [CreativeWorkshop skill](skills/creative-workshop/SKILL.md)
for both Claude Code and Codex. If you use only one, keep just its name after `--agent`.

```bash
npx skills add imagine-art/CreativeWorkshop-for-Agents --skill creative-workshop --agent claude-code codex --yes
```

The skill gives your agent instructions. Use the [setup prompt](#claude-code-codex-and-other-ai-agents)
above to install the local tools, or follow the [MCP guide](interfaces/interface-mcp/README.md)
to connect them directly. Run `npx skills list` in your project to check which agents have the skill,
and `npx skills update` to get its newest version.

### From the command line

With Git installed, run the commands for your system to make the same profile picture.

**macOS or Linux**

```bash
git clone --depth 1 https://github.com/imagine-art/CreativeWorkshop-for-Agents
cd CreativeWorkshop-for-Agents
bin/cw run image.social.retro-avatar examples/landscape.png -o retro-avatar.webp
```

**Windows PowerShell**

```powershell
git clone --depth 1 https://github.com/imagine-art/CreativeWorkshop-for-Agents
cd CreativeWorkshop-for-Agents
.\bin\cw.cmd run image.social.retro-avatar examples\landscape.png -o retro-avatar.webp
```

Open `retro-avatar.webp` in the project folder. You should see a **512 × 512** square crop
of the landscape with a vintage print effect. The original image stays unchanged.

## Example recipes

A **recipe** combines several tools into one job. In the [launch demo](docs/demo/README.md),
one recipe turns a NASA video and supplied captions into three clips and a cover.
The Instagram Reels recipe below generates its own captions from speech.

| Ask your agent | What you get |
| --- | --- |
| “Remove the background from this product photo.” | [A transparent cutout](recipes/image/product/clean-cutout.yaml) with even padding around the subject. |
| “Convert this image to an SVG logo.” | [A scalable vector graphic](recipes/image/logo/from-photo.yaml) with simplified colors and smooth outlines. |
| “Add captions and resize this video for Instagram Reels.” | [A vertical reel and a square clip](recipes/video/social/post-kit.yaml), an SRT subtitle file, a cover and an upload check. |
| “Remove background noise from my podcast.” | [Cleaner audio](recipes/audio/podcast/clean-and-loud.yaml) with less hum and hiss, shorter pauses and more even volume. |
| “Extract text from this scanned PDF.” | [An editable Markdown file](recipes/document/scan/to-markdown.yaml) created with offline OCR. |
| “Repair this STL file for 3D printing.” | [A repaired 3D mesh](recipes/3d/print/ready-mesh.yaml) centered on the build plate and saved as an STL. |

The [tool catalog](https://imagine-art.github.io/CreativeWorkshop-for-Agents/) also has guides to
[compress an image to a target size](https://imagine-art.github.io/CreativeWorkshop-for-Agents/jobs/compress-image-to-target-size.html),
[turn a video into a GIF](https://imagine-art.github.io/CreativeWorkshop-for-Agents/jobs/convert-video-to-gif.html)
and [convert a PDF to Word](https://imagine-art.github.io/CreativeWorkshop-for-Agents/jobs/convert-pdf-to-word.html).

### Find and preview a recipe

In the terminal, use `search` to find a tool by task, `describe` to check its settings
and `plan` to preview the steps without changing any files.

```bash
bin/cw search "cutout"
bin/cw describe image.product.clean-cutout
bin/cw plan image.product.clean-cutout examples/landscape.png
```

On Windows, replace `bin/cw` with `.\bin\cw.cmd`. To build your own recipe, start with
[an existing one](recipes/) and follow the [pipeline guide](AGENTS.md#3-pipelines).

## Audio and video guides

[@AtomNetw0rk](https://github.com/AtomNetw0rk) contributed these six tools and their guides,
along with a [fix for exact video crops](https://github.com/imagine-art/CreativeWorkshop-for-Agents/pull/385).
All seven changes shipped together in [#406](https://github.com/imagine-art/CreativeWorkshop-for-Agents/pull/406).

- [Find possible clipping in a recording](docs/guides/check-audio-clipping.md)
- [Check the join between two shots](docs/guides/check-shot-overlap.md)
- [Replace a section of picture](docs/guides/replace-picture-range.md)
- [Check the exposure and channel balance of a frame](docs/guides/check-video-scopes.md)
- [Measure picture motion between two cuts](docs/guides/measure-picture-motion.md)
- [Guide the eye with a moving spotlight](docs/guides/moving-spotlight.md)

## PDF forms, video privacy and animation

[@Sarim-Khan-err](https://github.com/Sarim-Khan-err) contributed the work behind these tools in [#345](https://github.com/imagine-art/CreativeWorkshop-for-Agents/pull/345).

- [Fill a PDF form](spec/capabilities/document/pdf/fill-form.yaml) with a JSON file of field names and values.
- [Track faces](spec/capabilities/video/analyze/track-faces.yaml) and [mask moving areas](spec/capabilities/video/effects/hide-areas.yaml). Check the result for missed faces before sharing it.
- [Inspect a media file](spec/capabilities/media/probe/info.yaml) for codecs, frame rate, audio and subtitle tracks.
- [Render a Lottie animation](spec/capabilities/animation/render/frames.yaml) as a ZIP of numbered PNG frames.

## How it works

- **Local processing.** CreativeWorkshop edits files on your computer. Check your AI assistant's privacy settings before sharing sensitive files with it.
- **Downloads on demand.** The launcher sets up Python and downloads tools into the project folder as you need them. Some tasks, such as transcribing speech, also download a model. Later runs reuse those downloads.
- **Batch editing.** Apply a recipe to a whole folder. For example, use [AI background removal](https://imagine-art.github.io/CreativeWorkshop-for-Agents/jobs/remove-image-background.html) on all your product photos at once.

## Star History

<a href="https://www.star-history.com/?repos=imagine-art%2FCreativeWorkshop-for-Agents&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=imagine-art/CreativeWorkshop-for-Agents&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=imagine-art/CreativeWorkshop-for-Agents&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=imagine-art/CreativeWorkshop-for-Agents&type=date&legend=top-left" />
 </picture>
</a>

## Contribute

[Request a new feature](https://github.com/imagine-art/CreativeWorkshop-for-Agents/issues/new?template=utility-request.yml),
[suggest an open-source tool](https://github.com/imagine-art/CreativeWorkshop-for-Agents/issues/new?template=tool-suggestion.yml)
or read the [contribution guide](CONTRIBUTING.md) to add a tool or recipe.

[Architecture](docs/ARCHITECTURE.md) · [Governance](GOVERNANCE.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md)

<!-- pioneers:start -->
## Pioneers

Every utility here exists because these people and projects built it first. Thank you.

<p align="left">
<a href="https://github.com/AcademySoftwareFoundation"><img src="https://github.com/AcademySoftwareFoundation.png?size=52" width="26" height="26" alt="AcademySoftwareFoundation" title="AcademySoftwareFoundation: OpenTimelineIO · powers 1 utility"></a>
<a href="https://github.com/adefossez"><img src="https://github.com/adefossez.png?size=52" width="26" height="26" alt="adefossez" title="adefossez: demucs · powers 2 utilities"></a>
<a href="https://github.com/ArtifexSoftware"><img src="https://github.com/ArtifexSoftware.png?size=52" width="26" height="26" alt="ArtifexSoftware" title="ArtifexSoftware: pdf2docx · powers 1 utility"></a>
<a href="https://github.com/blender"><img src="https://github.com/blender.png?size=52" width="26" height="26" alt="blender" title="blender: blender · powers 4 utilities"></a>
<a href="https://github.com/cdelker"><img src="https://github.com/cdelker.png?size=52" width="26" height="26" alt="cdelker" title="cdelker: ziamath · powers 1 utility"></a>
<a href="https://github.com/chaiNNer-org"><img src="https://github.com/chaiNNer-org.png?size=52" width="26" height="26" alt="chaiNNer-org" title="chaiNNer-org: spandrel · powers 1 utility"></a>
<a href="https://github.com/colour-science"><img src="https://github.com/colour-science.png?size=52" width="26" height="26" alt="colour-science" title="colour-science: colour · powers 3 utilities"></a>
<a href="https://github.com/contentauth"><img src="https://github.com/contentauth.png?size=52" width="26" height="26" alt="contentauth" title="contentauth: c2pa-python · powers 2 utilities"></a>
<a href="https://github.com/d2lang"><img src="https://github.com/d2lang.png?size=52" width="26" height="26" alt="d2lang" title="d2lang: d2 · powers 1 utility"></a>
<a href="https://github.com/danielgatis"><img src="https://github.com/danielgatis.png?size=52" width="26" height="26" alt="danielgatis" title="danielgatis: rembg · powers 3 utilities"></a>
<a href="https://github.com/deeplook"><img src="https://github.com/deeplook.png?size=52" width="26" height="26" alt="deeplook" title="deeplook: svglib · powers 1 utility"></a>
<a href="https://github.com/elalish"><img src="https://github.com/elalish.png?size=52" width="26" height="26" alt="elalish" title="elalish: manifold, manifold · powers 15 utilities"></a>
<a href="https://github.com/facelessuser"><img src="https://github.com/facelessuser.png?size=52" width="26" height="26" alt="facelessuser" title="facelessuser: coloraide · powers 12 utilities"></a>
<a href="https://github.com/FFmpeg"><img src="https://github.com/FFmpeg.png?size=52" width="26" height="26" alt="FFmpeg" title="FFmpeg: FFmpeg, FFmpeg · powers 109 utilities"></a>
<a href="https://github.com/fgnt"><img src="https://github.com/fgnt.png?size=52" width="26" height="26" alt="fgnt" title="fgnt: nara_wpe · powers 1 utility"></a>
<a href="https://github.com/fonttools"><img src="https://github.com/fonttools.png?size=52" width="26" height="26" alt="fonttools" title="fonttools: fonttools, fontspector, fonttools, skia-pathops, fonttools, skia-pathops, skia-pathops, fonttools · powers 45 utilities"></a>
<a href="https://github.com/geographiclib"><img src="https://github.com/geographiclib.png?size=52" width="26" height="26" alt="geographiclib" title="geographiclib: geographiclib-python · powers 1 utility"></a>
<a href="https://github.com/googlefonts"><img src="https://github.com/googlefonts.png?size=52" width="26" height="26" alt="googlefonts" title="googlefonts: comicneue, bangers · powers 2 utilities"></a>
<a href="https://github.com/h2non"><img src="https://github.com/h2non.png?size=52" width="26" height="26" alt="h2non" title="h2non: filetype.py · powers 2 utilities"></a>
<a href="https://github.com/harfbuzz"><img src="https://github.com/harfbuzz.png?size=52" width="26" height="26" alt="harfbuzz" title="harfbuzz: uharfbuzz, uharfbuzz, uharfbuzz, harfbuzz, uharfbuzz, uharfbuzz · powers 25 utilities"></a>
<a href="https://github.com/heuer"><img src="https://github.com/heuer.png?size=52" width="26" height="26" alt="heuer" title="heuer: segno · powers 2 utilities"></a>
<a href="https://github.com/hexgrad"><img src="https://github.com/hexgrad.png?size=52" width="26" height="26" alt="hexgrad" title="hexgrad: kokoro · powers 1 utility"></a>
<a href="https://github.com/hMatoba"><img src="https://github.com/hMatoba.png?size=52" width="26" height="26" alt="hMatoba" title="hMatoba: Piexif · powers 3 utilities"></a>
<a href="https://github.com/huggingface"><img src="https://github.com/huggingface.png?size=52" width="26" height="26" alt="huggingface" title="huggingface: transformers · powers 1 utility"></a>
<a href="https://github.com/inkstitch"><img src="https://github.com/inkstitch.png?size=52" width="26" height="26" alt="inkstitch" title="inkstitch: pystitch · powers 2 utilities"></a>
<a href="https://github.com/itfoundry"><img src="https://github.com/itfoundry.png?size=52" width="26" height="26" alt="itfoundry" title="itfoundry: Poppins · powers 108 utilities"></a>
<a href="https://github.com/jgm"><img src="https://github.com/jgm.png?size=52" width="26" height="26" alt="jgm" title="jgm: pandoc · powers 1 utility"></a>
<a href="https://github.com/JohannesBuchner"><img src="https://github.com/JohannesBuchner.png?size=52" width="26" height="26" alt="JohannesBuchner" title="JohannesBuchner: imagehash · powers 4 utilities"></a>
<a href="https://github.com/jsvine"><img src="https://github.com/jsvine.png?size=52" width="26" height="26" alt="jsvine" title="jsvine: pdfplumber · powers 1 utility"></a>
<a href="https://github.com/laggykiller"><img src="https://github.com/laggykiller.png?size=52" width="26" height="26" alt="laggykiller" title="laggykiller: thorvg-python · powers 3 utilities"></a>
<a href="https://github.com/letmaik"><img src="https://github.com/letmaik.png?size=52" width="26" height="26" alt="letmaik" title="letmaik: rawpy · powers 1 utility"></a>
<a href="https://github.com/librosa"><img src="https://github.com/librosa.png?size=52" width="26" height="26" alt="librosa" title="librosa: librosa · powers 16 utilities"></a>
<a href="https://github.com/libvips"><img src="https://github.com/libvips.png?size=52" width="26" height="26" alt="libvips" title="libvips: libvips, pyvips · powers 2 utilities"></a>
<a href="https://github.com/linebender"><img src="https://github.com/linebender.png?size=52" width="26" height="26" alt="linebender" title="linebender: resvg, resvg, resvg, resvg, resvg, resvg · powers 27 utilities"></a>
<a href="https://github.com/Lymphatus"><img src="https://github.com/Lymphatus.png?size=52" width="26" height="26" alt="Lymphatus" title="Lymphatus: caesium-clt · powers 3 utilities"></a>
<a href="https://github.com/MangoLion"><img src="https://github.com/MangoLion.png?size=52" width="26" height="26" alt="MangoLion" title="MangoLion: stretchystudio · powers 1 utility"></a>
<a href="https://github.com/matplotlib"><img src="https://github.com/matplotlib.png?size=52" width="26" height="26" alt="matplotlib" title="matplotlib: matplotlib · powers 1 utility"></a>
<a href="https://github.com/MatthiasValvekens"><img src="https://github.com/MatthiasValvekens.png?size=52" width="26" height="26" alt="MatthiasValvekens" title="MatthiasValvekens: pyHanko · powers 2 utilities"></a>
<a href="https://github.com/MediaArea"><img src="https://github.com/MediaArea.png?size=52" width="26" height="26" alt="MediaArea" title="MediaArea: MediaInfo · powers 1 utility"></a>
<a href="https://github.com/MeirKriheli"><img src="https://github.com/MeirKriheli.png?size=52" width="26" height="26" alt="MeirKriheli" title="MeirKriheli: python-bidi · powers 18 utilities"></a>
<a href="https://github.com/meodai"><img src="https://github.com/meodai.png?size=52" width="26" height="26" alt="meodai" title="meodai: color-names · powers 1 utility"></a>
<a href="https://github.com/microsoft"><img src="https://github.com/microsoft.png?size=52" width="26" height="26" alt="microsoft" title="microsoft: markitdown · powers 2 utilities"></a>
<a href="https://github.com/mikedh"><img src="https://github.com/mikedh.png?size=52" width="26" height="26" alt="mikedh" title="mikedh: trimesh · powers 13 utilities"></a>
<a href="https://github.com/mozman"><img src="https://github.com/mozman.png?size=52" width="26" height="26" alt="mozman" title="mozman: ezdxf · powers 2 utilities"></a>
<a href="https://github.com/notofonts"><img src="https://github.com/notofonts.png?size=52" width="26" height="26" alt="notofonts" title="notofonts: latin-greek-cyrillic, latin-greek-cyrillic, latin-greek-cyrillic, latin-greek-cyrillic, devanagari · powers 63 utilities"></a>
<a href="https://github.com/nvkelso"><img src="https://github.com/nvkelso.png?size=52" width="26" height="26" alt="nvkelso" title="nvkelso: natural-earth-vector, natural-earth-vector · powers 2 utilities"></a>
<a href="https://github.com/ocrmypdf"><img src="https://github.com/ocrmypdf.png?size=52" width="26" height="26" alt="ocrmypdf" title="ocrmypdf: OCRmyPDF · powers 1 utility"></a>
<a href="https://github.com/open-mmlab"><img src="https://github.com/open-mmlab.png?size=52" width="26" height="26" alt="open-mmlab" title="open-mmlab: mmpose · powers 1 utility"></a>
<a href="https://github.com/openai"><img src="https://github.com/openai.png?size=52" width="26" height="26" alt="openai" title="openai: whisper · powers 4 utilities"></a>
<a href="https://github.com/opencv"><img src="https://github.com/opencv.png?size=52" width="26" height="26" alt="opencv" title="opencv: opencv-python, opencv-python · powers 24 utilities"></a>
<a href="https://github.com/OpenNMT"><img src="https://github.com/OpenNMT.png?size=52" width="26" height="26" alt="OpenNMT" title="OpenNMT: CTranslate2 · powers 4 utilities"></a>
<a href="https://github.com/Pacidus"><img src="https://github.com/Pacidus.png?size=52" width="26" height="26" alt="Pacidus" title="Pacidus: py-ssimulacra2 · powers 1 utility"></a>
<a href="https://github.com/pdfcpu"><img src="https://github.com/pdfcpu.png?size=52" width="26" height="26" alt="pdfcpu" title="pdfcpu: pdfcpu · powers 12 utilities"></a>
<a href="https://github.com/PeterL1n"><img src="https://github.com/PeterL1n.png?size=52" width="26" height="26" alt="PeterL1n" title="PeterL1n: RobustVideoMatting · powers 2 utilities"></a>
<a href="https://github.com/psd-tools"><img src="https://github.com/psd-tools.png?size=52" width="26" height="26" alt="psd-tools" title="psd-tools: psd-tools · powers 1 utility"></a>
<a href="https://github.com/PyAV-Org"><img src="https://github.com/PyAV-Org.png?size=52" width="26" height="26" alt="PyAV-Org" title="PyAV-Org: PyAV · powers 21 utilities"></a>
<a href="https://github.com/pymupdf"><img src="https://github.com/pymupdf.png?size=52" width="26" height="26" alt="pymupdf" title="pymupdf: PyMuPDF · powers 25 utilities"></a>
<a href="https://github.com/pypdfium2-team"><img src="https://github.com/pypdfium2-team.png?size=52" width="26" height="26" alt="pypdfium2-team" title="pypdfium2-team: pypdfium2 · powers 2 utilities"></a>
<a href="https://github.com/python-pillow"><img src="https://github.com/python-pillow.png?size=52" width="26" height="26" alt="python-pillow" title="python-pillow: Pillow · powers 57 utilities"></a>
<a href="https://github.com/pyvista"><img src="https://github.com/pyvista.png?size=52" width="26" height="26" alt="pyvista" title="pyvista: fast-simplification · powers 13 utilities"></a>
<a href="https://github.com/qpdf"><img src="https://github.com/qpdf.png?size=52" width="26" height="26" alt="qpdf" title="qpdf: qpdf · powers 9 utilities"></a>
<a href="https://github.com/RapidAI"><img src="https://github.com/RapidAI.png?size=52" width="26" height="26" alt="RapidAI" title="RapidAI: RapidOCR · powers 2 utilities"></a>
<a href="https://github.com/rastikerdar"><img src="https://github.com/rastikerdar.png?size=52" width="26" height="26" alt="rastikerdar" title="rastikerdar: vazirmatn, vazirmatn, vazirmatn, vazirmatn · powers 5 utilities"></a>
<a href="https://github.com/Rikorose"><img src="https://github.com/Rikorose.png?size=52" width="26" height="26" alt="Rikorose" title="Rikorose: DeepFilterNet · powers 1 utility"></a>
<a href="https://github.com/rism-digital"><img src="https://github.com/rism-digital.png?size=52" width="26" height="26" alt="rism-digital" title="rism-digital: verovio · powers 1 utility"></a>
<a href="https://github.com/roniemartinez"><img src="https://github.com/roniemartinez.png?size=52" width="26" height="26" alt="roniemartinez" title="roniemartinez: latex2mathml · powers 1 utility"></a>
<a href="https://github.com/rosettatype"><img src="https://github.com/rosettatype.png?size=52" width="26" height="26" alt="rosettatype" title="rosettatype: hyperglot · powers 1 utility"></a>
<a href="https://github.com/rtmigo"><img src="https://github.com/rtmigo.png?size=52" width="26" height="26" alt="rtmigo" title="rtmigo: img2texture · powers 1 utility"></a>
<a href="https://github.com/RxLaboratory"><img src="https://github.com/RxLaboratory.png?size=52" width="26" height="26" alt="RxLaboratory" title="RxLaboratory: Duik · powers 1 utility"></a>
<a href="https://github.com/sbraz"><img src="https://github.com/sbraz.png?size=52" width="26" height="26" alt="sbraz" title="sbraz: pymediainfo · powers 1 utility"></a>
<a href="https://github.com/scikit-image"><img src="https://github.com/scikit-image.png?size=52" width="26" height="26" alt="scikit-image" title="scikit-image: scikit-image · powers 18 utilities"></a>
<a href="https://github.com/scour-project"><img src="https://github.com/scour-project.png?size=52" width="26" height="26" alt="scour-project" title="scour-project: scour · powers 5 utilities"></a>
<a href="https://github.com/Inochi2D"><img src="https://github.com/Inochi2D.png?size=52" width="26" height="26" alt="seagetch (via Inochi2D)" title="seagetch (via Inochi2D): example-models · powers 1 utility"></a>
<a href="https://github.com/shapely"><img src="https://github.com/shapely.png?size=52" width="26" height="26" alt="shapely" title="shapely: shapely · powers 2 utilities"></a>
<a href="https://github.com/ShiqiYu"><img src="https://github.com/ShiqiYu.png?size=52" width="26" height="26" alt="ShiqiYu" title="ShiqiYu: libfacedetection · powers 21 utilities"></a>
<a href="https://github.com/SYSTRAN"><img src="https://github.com/SYSTRAN.png?size=52" width="26" height="26" alt="SYSTRAN" title="SYSTRAN: faster-whisper · powers 4 utilities"></a>
<a href="https://github.com/Tau-J"><img src="https://github.com/Tau-J.png?size=52" width="26" height="26" alt="Tau-J" title="Tau-J: rtmlib · powers 1 utility"></a>
<a href="https://github.com/thorvg"><img src="https://github.com/thorvg.png?size=52" width="26" height="26" alt="thorvg" title="thorvg: thorvg · powers 3 utilities"></a>
<a href="https://github.com/typst"><img src="https://github.com/typst.png?size=52" width="26" height="26" alt="typst" title="typst: typst · powers 7 utilities"></a>
<a href="https://github.com/visioncortex"><img src="https://github.com/visioncortex.png?size=52" width="26" height="26" alt="visioncortex" title="visioncortex: vtracer · powers 3 utilities"></a>
<a href="https://github.com/WhyNotHugo"><img src="https://github.com/WhyNotHugo.png?size=52" width="26" height="26" alt="WhyNotHugo" title="WhyNotHugo: python-barcode · powers 1 utility"></a>
<a href="https://github.com/xhtml2pdf"><img src="https://github.com/xhtml2pdf.png?size=52" width="26" height="26" alt="xhtml2pdf" title="xhtml2pdf: xhtml2pdf · powers 1 utility"></a>
<a href="https://github.com/zeux"><img src="https://github.com/zeux.png?size=52" width="26" height="26" alt="zeux" title="zeux: meshoptimizer · powers 2 utilities"></a>
<a href="https://github.com/zxing-cpp"><img src="https://github.com/zxing-cpp.png?size=52" width="26" height="26" alt="zxing-cpp" title="zxing-cpp: zxing-cpp · powers 1 utility"></a>
</p>

<sub>84 pioneers · who built what: [PIONEERS.md](PIONEERS.md)</sub>
<!-- pioneers:end -->

## License

CreativeWorkshop is an [Imagine Art](https://www.imagine.art) project licensed under
[Apache 2.0](LICENSE). Each tool and model has its own license. Check [NOTICE](NOTICE)
for usage restrictions and [PIONEERS.md](PIONEERS.md) for credits.
