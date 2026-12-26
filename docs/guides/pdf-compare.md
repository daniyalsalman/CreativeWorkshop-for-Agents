# Compare two PDFs page by page

Put the original first and pass the newer file with `--revised`.

```sh
bin/cw run document.pdf.compare original.pdf --revised revised.pdf -o changes.pdf
```

On Windows, use `bin\cw.cmd` instead of `bin/cw`.

Each report page starts with the source page number and its status. Changed
pages show the revised page in grey with the differences highlighted.

| Colour | What happened at that spot |
| --- | --- |
| Blue | It got lighter, as when a word was removed. |
| Orange | It got darker, as when a word was added. |
| Purple | The colour changed with little or no change in brightness. |

The comparison uses the visible crop and rotation of each page, including
scans, form values and visible annotations. It lines up the top left corners
without stretching the pages. A change in page size counts even on a blank
page. Pages are matched by number, so inserting a page in the middle can
shift every later comparison. Extra pages at the end are marked Added or
Removed and shown in full.

To review only the differences, use

```sh
bin/cw run document.pdf.compare original.pdf --revised revised.pdf --pages changed -o changes.pdf
```

The report keeps the source page numbers. If nothing changed, it contains
one summary page. The output is a visual report with raster images of the
pages. It ignores metadata, invisible text and changes to link destinations.

| Setting | Default | What it changes |
| --- | --- | --- |
| `pages` | `all` | Use `changed` to skip unchanged pages. |
| `tolerance` | `0` | Ignore a pixel if every RGB channel differs by at most this amount (0–255). Try 5 for small scan variations. |
| `dpi` | `144` | Compare at 72–300 dpi. Lower this for large pages. The combined page must fit within 16 million pixels and 16,000 pixels on each side. |
