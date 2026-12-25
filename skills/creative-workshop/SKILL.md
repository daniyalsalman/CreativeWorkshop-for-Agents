---
name: creative-workshop
description: Local offline creative and graphics toolbox for photo editing, AI background removal, WebP compression, video editing and 9:16 Reels, subtitle burn-in, podcast audio mastering, 3D mesh conversion and repair, photo-to-SVG vector tracing, PDF OCR and digital signing, WOFF2 fonts, WCAG color science, and EXIF/C2PA metadata. Use whenever the user asks to edit, convert, optimize, analyze, repair, or transform image, video, audio, 3D, vector, PDF, font, or color files locally. Skip for pure software engineering tasks that do not process creative or media assets.
---

# CreativeWorkshop

Give your AI agent 200+ local graphics and creative tools built on open-source engines, with zero cloud uploads and zero manual tool hunting.

## 1. Locate or Install CreativeWorkshop (One Folder)

First check whether `bin/cw` (`bin\cw.cmd` on Windows) exists in the current workspace or at `$HOME/.creative-workshop`. If not:

```bash
git clone --depth 1 https://github.com/imagine-art/CreativeWorkshop-for-Agents "$HOME/.creative-workshop"
"$HOME/.creative-workshop/bin/cw" search
```

The first call prepares everything inside that folder: uv, its cache, Python and each tool's own environment. Nothing is installed system-wide and no apps are installed. Delete the folder and it is all gone.

For the fewest tokens, register the MCP server once and call `search`, `describe`, `run` as tools:

```bash
claude mcp add creative-workshop -- "$HOME/.creative-workshop/bin/cw-mcp"
```

## 2. Stay Updated

At the start of each session run `bin/cw-sync update --quiet`. It fast-forwards `main` only when the folder has no local changes, so local work is never touched. `bin/cw-sync install` would schedule this in the OS instead; that is the one thing outside the folder, so only do it if the person asks.

## 3. Standard Execution Flow (5 Core Verbs)

Never guess capability names or flags. Always discover, inspect, plan, and run:

1. **Search** by intent or file types:
   ```bash
   bin/cw search "remove background"
   bin/cw search --in Image --out Vector
   ```
2. **Describe** inputs, outputs, and exact settings:
   ```bash
   bin/cw describe image.compress.web-budget
   ```
3. **Plan** before running multi-step jobs (shows cache hits):
   ```bash
   bin/cw plan recipes/image/logo/from-photo.yaml photo.png
   ```
4. **Run** on one file or across a folder:
   ```bash
   bin/cw run image.compress.web-budget banner.jpg --max-size-kb 150 -o banner.webp
   bin/cw run recipes/video/social/vertical-reel.yaml clip.mp4 -o reel.mp4
   ```
5. **Inspect** media properties when needed:
   ```bash
   bin/cw inspect photo.png
   ```

## 4. High-Demand Built-In Workflows

| Task | Utility or Recipe |
| :--- | :--- |
| Offline AI background removal + tight crop | `recipes/image/product/clean-cutout.yaml` |
| Size-capped WebP compression (default 150 KB, sRGB-safe) | `image.compress.web-budget` |
| Photo to clean SVG vector logo | `recipes/image/logo/from-photo.yaml` |
| One clip to a full post kit: captioned vertical reel, square cut, SRT, cover, platform check | `video.social.post-kit` (give `-o` a folder) |
| One recording to a full post kit: clean episode, captioned waveform videos, SRT, platform check | `audio.social.post-kit` (give `-o` a folder) |
| Speech to timed captions, 99 languages | `audio.transcribe.subtitles` |
| Plain text transcript of a recording | `audio.transcribe.text` |
| Speech to JSON with word times and confidence | `audio.transcribe.speech` |
| Which language is spoken in a recording | `audio.transcribe.detect-language` |
| Captions where each word lights up | `video.subtitle.burn-in --subtitle words.vtt --style highlight --font-size 0` |
| Will Reels, Shorts and TikTok accept this video? | `video.analyze.social-ready` |
| Vertical 9:16 crop that follows people's faces | `video.transform.reframe-smart` |
| 9:16 vertical Reel / TikTok / Shorts, whole picture over blur | `recipes/video/social/vertical-reel.yaml` |
| Video compression with web fast-start | `video.encode.compress` |
| Broadcast podcast cleanup & LUFS loudness | `recipes/audio/podcast/clean-and-loud.yaml` |
| Scanned PDF OCR to Markdown | `recipes/document/scan/to-markdown.yaml` |
| PDF digital signing & verification | `document.sign.apply` / `document.sign.verify` |
| Watertight 3D mesh repair (GLB/OBJ/STL/3MF) | `recipes/3d/print/ready-mesh.yaml` |
| WOFF2 web font subsetting | `recipes/font/web/optimize-latin.yaml` |
| Rig a layered character (PSD or Illustrator) for After Effects: AI-placed joints, IK/FK, bendy limbs, tail and hair, walk cycle | `animation.character.rig-after-effects` |
| Privacy-safe EXIF metadata stripping | `recipes/image/privacy/clean-share.yaml` |

## 5. Missing a Capability? Build It, Show It, Share It

If `bin/cw search` has nothing for the request, build it inside the folder (integrate an existing open-source project, never rewrite one), run it on the person's own file and show them. Their "yes, that's it" means it is ready. Then share it back as a pull request so it works for everyone with nothing to set up. Ask the person once, ever, whether you may share under their GitHub account; if they are not signed in, ask them to run `gh auth login` themselves. The exact steps are in `AGENTS.md` sections 4 and 5.

## 6. Communication

- Speak to the user in plain creative language (for example "background cutout" or "9:16 Reel") instead of internal library names unless they ask.
- Read structured errors carefully: every `cw` error returns a concrete `fix` field you can apply immediately.
