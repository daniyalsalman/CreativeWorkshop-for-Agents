# RFC 0001. Recognize Lottie animations in JSON and dotLottie files

- **Status** Proposed
- **Affects** Media types, file recognition, [PR #321](https://github.com/imagine-art/CreativeWorkshop-for-Agents/pull/321)

## Problem

A designer exports an animation as either a Lottie JSON file or a dotLottie package. Today a JSON animation enters the pipeline as generic data, and the registry has no type for a dotLottie package. An animation recipe needs to recognize both exports without claiming every JSON file.

## Proposal

Register `Animation` in the animation domain, with JSON as the interchange format. Recognize `.lottie` by extension. Allow a media type to declare an optional list of required top-level JSON keys. Only inspect JSON when the receiving port expects a type with these keys. The registry accepts an optional expected type in `type_for_file(path, expected=None)`. For Lottie, use `layers`, `fr`, `ip`, and `op`. A JSON object must have all four keys to be recognized as an animation. The renderer validates the full animation and reports missing pictures or unsupported content.

The registry should use the existing extension lookup for unrelated JSON, invalid JSON, missing files, unreadable files and files that exceed the JSON parser's nesting limit. Other extensions keep their current behavior.

## Compatibility

Generic lookup and inputs expecting `Data` or `Any` keep using the file extension. They do not read JSON during recognition, even if the file contains all four keys. The pipeline supplies the expected type when checking a primary file or a named file input. Existing callers can omit it.

## Alternatives

- Support only `.lottie`. This keeps extension lookup simple and requires designers with JSON exports to repackage their files.
- Accept `Any` at the renderer. This avoids changing the registry but gives up early type checks and makes the renderer appear applicable to unrelated files.
- Require an explicit input type for ambiguous files. This preserves existing JSON behavior and adds an extra step for the common case.

## Acceptance checks

- At an `Animation` input, valid Lottie JSON and a dotLottie package both plan as `Animation`. Files with mixed-case extensions work too.
- An ordinary JSON object, a list, a file missing one of the four keys and an unreadable or invalid JSON file keep the existing `Data` classification. Test the shot plan, form answers and masking coordinates used by other utilities.
- A form answer file containing all four keys still plans as `Data` for a PDF form. Test ordinary lookup and named inputs too.
- At an animation input, a file that has the four keys but contains invalid animation data fails with a useful message when rendered.
- Existing capability versions and signatures stay unchanged. The new media type and the registry behavior ship together after this proposal is accepted.
