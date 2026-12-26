# Print a folded PDF booklet

Start with a PDF in reading order, with the front cover on page 1. To make an
A5 booklet on A4 sheets, run

```sh
bin/cw run document.pdf.booklet handout.pdf -o booklet.pdf
```

Print `booklet.pdf` in landscape at actual size, **double-sided, flip on the
short edge**. Choose one PDF page per side and turn off the printer's booklet
mode and blank-page skipping. Each PDF page already represents one side of a
sheet. Nest the sheets with the cover on the outside and fold down the middle.

For a right-bound booklet on US Letter with quarter-inch margins, run

```sh
bin/cw run document.pdf.booklet handout.pdf --paper us-letter --binding right --margin_mm 6.35 -o booklet.pdf
```

On Windows, use `bin\cw.cmd` in place of `bin/cw`.

Booklet creation stops if the PDF has optional layers because hidden artwork
could appear in print. In your design app, show only the artwork you want to
print, export a copy without layers, and use that copy for the booklet.

| Setting | Default | What it changes |
| --- | --- | --- |
| `paper` | `a4` | Unfolded sheet size. Choose `a3`, `a4`, `a5`, `us-letter` or `us-legal`. |
| `margin_mm` | `5` | Inset each page by 0 to 50 mm on all four edges. The default leaves at least 10 mm between pages across the fold. |
| `binding` | `left` | Choose `right` to swap page positions on every side without mirroring the artwork. |

## Check the sheet order

For eight pages with the spine on the left, the output looks like this.

| Sheet | Front, left to right | Back, left to right |
| --- | --- | --- |
| Outer | 8, 1 | 2, 7 |
| Inner | 6, 3 | 4, 5 |

Each sheet holds four pages. A five-page handout uses the same layout with
pages 6 through 8 blank. Existing blank pages stay in place. If you want the
last page to be the back cover, insert any needed blanks before it yourself.

Each visible page is centered and scaled proportionally, respecting its crop
and rotation. Selectable text and vector artwork stay intact. Scans remain
images. Printable annotations and form field appearances become static page
content. Hidden and screen-only notes are excluded. Interactive links and
bookmarks are omitted. The original PDF stays editable.
