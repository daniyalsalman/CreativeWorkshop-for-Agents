# Put front and back scans in reading order

Scan the fronts in reading order into `fronts.pdf`. Flip the stack and scan
the backs into `backs.pdf`. If the first back belongs to the first sheet, run

```sh
bin/cw run document.pdf.interleave fronts.pdf --backs backs.pdf -o handout.pdf
```

If the backs came out last sheet first, use

```sh
bin/cw run document.pdf.interleave fronts.pdf --backs backs.pdf --back_order reversed -o handout.pdf
```

On Windows, use `bin\cw.cmd` in place of `bin/cw`.

For fronts 1, 3, 5 and backs 6, 4, 2, the second command produces
1, 2, 3, 4, 5, 6. If the last sheet has no back, omit it from the backs
file. The last front stays at the end. Both files must have at least one page.

Turn off automatic blank-page removal. A skipped blank in the middle can
shift all later pages, even when the counts look right. If the counts differ
by more than one or there are extra backs, the command stops and reports both
counts so you can check the scans.

Pages keep their original sizes, crops, rotations and searchable text. For
PDFs with optional layers, export a flat copy with the desired layers visible
before combining the scans.
