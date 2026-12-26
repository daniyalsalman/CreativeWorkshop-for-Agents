# RFC 0002: Detect the direction of text to shape or measure

- **Status:** proposed
- **Affects:** `font.shape.text@1`, `font.shape.measure@1`, [issue #340](https://github.com/imagine-art/CreativeWorkshop-for-Agents/issues/340)

## Problem

Both utilities lay text out left to right unless they are told otherwise, also when it is Urdu, Arabic or Hebrew. The run succeeds with a wrong result: letters join wrongly, the glyphs come out in reverse and the width is off. With DejaVu Sans at size 32, سلام measures 77.4 instead of 65.7.

`font.render.text` already detects the direction, so a preview and its measurement disagree.

## Proposal

Add `auto` as an optional direction in both `@1` contracts. Keep their `ltr` default. Make `auto` the default in `@2` of both contracts when the two versions can coexist. The new default is shown below.

```yaml
direction: { type: string, enum: [auto, ltr, rtl], default: auto, description: "..." }
```

`auto` means right to left when the text has letters of a right-to-left script and no left-to-right letters (such as Latin, Cyrillic or Chinese) and no Latin, Arabic or Persian digits. All other text is left to right.

## Compatibility

- `ltr` and `rtl` work as before.
- In `@2`, without a direction, only text made of right-to-left letters, with spaces and punctuation, gives a new result.
- Text that mixes both directions, such as سلام 2026, keeps today's result. Laying it out properly means splitting it into runs, which this proposal leaves out.
- No recipe in this repository uses either utility. Existing callers pinned to `@1` must retain their layout and measured width unless they opt into `auto`.

## Alternatives

- **Keep `ltr` as the default in both versions.** Nothing changes for existing calls, but people who don't know the setting still get wrong results.
- **Refuse right-to-left text without a direction.** This avoids wrong results but stops runs that finish today.
- **Split mixed text into runs.** This is the complete solution. It needs a bidirectional text library and changes what one list of glyphs means.

## Acceptance checks

- With `@1`, omitting direction gives the same glyphs and width as explicit `ltr` for every script.
- With `@2`, Urdu, Arabic and Hebrew words give the same result without a direction as with `rtl`.
- Latin, Chinese, digits (Latin, Arabic and Persian), empty text and mixed text give the same result without a direction as with `ltr`.
- Explicit `auto` in either version gives the same result as the `@2` default.
- Both utilities report the same direction and width for the same text.
