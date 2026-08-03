# outputs/ — deliverables (DOE Execution artifacts)

Manufacturing-ready results the user actually consumes: Gerber zips, BOM,
CPL, renders. One folder per project, one dated subfolder per export run:

```
outputs/<project>/<export-name-YYYY-MM-DD>/
```

Rules (see AGENTS.md § Artifact management):

- Everything here is a **deliverable**, produced by `.claude/scripts/mfgexport.py`
  (which archives each run here automatically, in addition to the Desktop copy
  the user uploads from).
- Contents are gitignored by default. To version a specific fab record
  (the exact files a board was ordered with), `git add -f` that subfolder.
- Never edit files in place — a corrected export is a NEW dated run.
- Intermediates (debug JSON, scratch captures, logs) do NOT belong here —
  they go to `.tmp/`, which is deletable at any time.
