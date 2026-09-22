# Reading Technical Datasheets

How to get *correct* information out of a component PDF. The governing idea:
**a datasheet is three different documents interleaved, and each one fails
differently when you read it the wrong way.** Pick the extraction method per
artifact, never per document.

| Artifact | What it is | Read it how | Failure if you don't |
|---|---|---|---|
| **Figures** | Layout examples, land patterns, application circuits, block diagrams, mechanical drawings | **LOOK at a high-DPI crop.** `datasheet.py figures --render` | Reconstructing a diagram from extracted text invents connections that aren't there |
| **Numbers** | Electrical characteristics, absolute maxima, timing, recommended operating conditions | **Extract the cell grid** from the text layer. `datasheet.py tables` | Transcribing MIN/TYP/MAX off an image drops a sign, a decimal, or a whole column |
| **Curves** | Derating, RDS(on) vs VGS, efficiency, R vs T, load regulation | **Digitize the vector polyline** against a fitted axis. `datasheet.py curve` | Eyeballing a plot is a guess; measured error vs a standard is ~50x worse |

Tooling: `.claude/scripts/datasheet.py` (see its module docstring for the full
command list). Task loop for turning this into copper: skill `datasheet-layout`.

---

## 1. Why not just run the PDF through a converter?

Tested against a local MinerU/marker/surya pipeline (`../PDF to Markdown`, an
academic-paper converter built on the same DOE framework). It is the right tool
for *prose* — multi-column reading order, LaTeX formula OCR, reference parsing.
It is the wrong default here, for three measured reasons:

1. **Datasheets already have a text layer.** Across this repo's cache
   (TMC2209, ADS1115, BMI088, MAX31865, MAX-M10S, MMC5983MA), **every
   multi-page PDF has an embedded text layer on essentially every page**. The
   only exception is a 1-page mechanical drawing (`cr2032holder`, 0 text
   pages / 2613 vector objects). OCR is the exception to detect and route
   around, not the pipeline to build. `datasheet.py text` warns when a page
   has no usable text layer.
2. **ML extraction introduces errors you then have to repair.** That repo needs
   ~840 lines of `post_processor.py` — spaced-decimal repair, false-math
   stripping, garbled-URL reconstruction — to undo what its own extractor did.
   For prose that's an acceptable trade. For a number that sets a gate resistor
   it is not: the text layer is *ground truth*, and a model's transcription of
   it is a hypothesis.
3. **Whole-document conversion is the wrong unit of work.** You want 2 pages of
   an 83-page datasheet. Converting all 83 costs minutes and model weights to
   produce mostly marketing copy.

**What IS worth taking from that pipeline** — and is now implemented here:
its SOP_03 Step 2 (*extract the region bbox → render at high DPI → look at the
image*) is exactly right, and is the basis of `figures --render`. Its ligature
and spaced-decimal repairs apply verbatim to vendor PDFs. Its structural
lesson — SOPs as directives, processors as execution — is the DOE split this
repo already uses.

Escalate to MinerU only for a **scanned** datasheet (no text layer, many
pages). For a scanned single page, render and look; that is cheaper and more
reliable than standing up an OCR stack.

---

## 2. Verified text-layer traps

Each of these was reproduced on a datasheet in this repo's cache. They all
corrupt **numbers or units**, which is why they matter more than prose defects.

### 2.1 A leading minus is often its own text run

ADS1115 p7: the y-axis labels read `-60 -40 -20 0 20 40 60`, but
`get_text("words")` returns `60 40 20 0 20 40 60` plus three orphan `-` words
at a different x. Naive parsing yields a *symmetric positive* axis — the fit
collapses to slope 0 and every digitized value is wrong by up to full scale.

Fix (in `_ticks`): reattach a `-`/`−`/`–` word whose right edge is within
~6 pt of the number's left edge and whose baseline matches. After the fix the
axis fits **r² = 1.000000**.

### 2.2 A Symbol-font micro sign vanishes, leaving a bare "m"

ADS1115 p7 axis title extracts as `Integral Nonlinearity ( V)` followed by a
lone `m`. The real unit is **µV**. Read literally you get mV — a **1000x**
error, in the direction that makes a bad design look fine.

This is deliberately **not** auto-corrected: rewriting `( V)` to either mV or
µV is a guess, and both guesses are catastrophic. `warn_text_layer()` flags it
and tells you to confirm against the render. **Never take a unit prefix from
the text layer alone when the parentheses look damaged.**

### 2.3 Minus signs, micro signs and ohms have several codepoints each

Vendor PDFs emit U+2212 MINUS, U+2013 EN DASH, U+00B5 MICRO SIGN, U+03BC GREEK
MU, U+2126 OHM SIGN and U+03A9 GREEK OMEGA interchangeably. `float()` throws on
U+2212; a grep for `Ω` silently misses half the document. `normalize()`
canonicalizes all of these, and `find` runs on normalized text so a search for
`Ω` matches both spellings.

### 2.4 Spaced decimals

`1 . 25`, `0. 275`, `4 .7` appear in the text layer of TMC2209, BMI088,
ADS1115 and MAX31865. Bounded repair only (digit-dot-digit), so it cannot glue
unrelated text together.

### 2.5 Ligatures

u-blox PDFs are the worst offender here — `maxm10s` has `ﬁ`/`ﬂ` ligatures on
**18 of 23 pages**, which break any regex containing "specification",
"configuration" or "fix".

### 2.6 Two-column pages interleave in the raw text stream

`page.get_text()` without `sort=True` returns the left and right columns
line-alternated, which reads as nonsense and makes ranges like
"−40 … +125 °C" straddle a column boundary. `page_text()` sorts by default;
`text --raw` opts out.

---

## 3. Tables: exact numbers, and when the grid is a guess

`datasheet.py tables <name> --pages 4-5 [--grep RE] [--csv]`

Two strategies, tried in order:

- **`lines`** — rules the table by its drawn borders. Correct grouping. Works
  on TI, Trinamic, Bosch, Analog/Maxim.
- **`text`** — falls back to column alignment when a vendor draws no rules.
  Required for u-blox (`maxm10s` p12 yields 0 tables with `lines`, 1 with
  `text`).

**The fallback's caveat is printed with the table and must be respected:** with
`text`, the *values* are still exact text-layer extractions, but the *column
grouping* is inferred and can split a header mid-word (`Symbol` → `S` +
`ymbol`). Cross-check the header against the render; trust the numbers.

If both strategies find nothing, the specs are laid out as free text — use
`figures --render` on that page and read the crop.

---

## 4. Curves: digitize, don't squint

`datasheet.py curve <name> --page 7 [--frame N] [--samples 20]`

Most datasheet charts are **vector art**, so the curve is a polyline with exact
coordinates already in the file. The procedure:

1. Find plot frames (rectangles > 80x60 pt).
2. Harvest numeric tick labels in the bands beside each frame, reattaching
   detached minus glyphs (§2.1).
3. Least-squares fit pixel → value. Try linear; if r² ≤ 0.9995, try log10 for
   log axes.
4. **Gate on the fit.** If neither fits, print the ticks actually read and
   *refuse to emit numbers*, pointing at `figures --render` instead. A silently
   mis-calibrated axis is worse than no answer.
5. Map every polyline fully inside the frame, in **path order — never sorted by
   x**, so a curve that doubles back (hysteresis, S-curves) isn't rewritten.
   Non-monotonic curves are flagged.

**Measured accuracy.** MAX31865 p10 is a PT100 resistance-vs-temperature curve,
so IEC 60751 gives independent ground truth:

| T (°C) | Digitized | IEC 60751 | Error |
|---|---|---|---|
| −199.96 | 18.692 Ω | 18.537 Ω | 0.8 % |
| −0.09 | 100.22 Ω | 100.00 Ω | 0.22 % |
| 134.12 | 151.52 Ω | 151.379 Ω | **0.09 %** |
| 749.96 | 360.72 Ω | 360.626 Ω | **0.03 %** |

0.03–0.8 %, best mid-scale where the trace is thickest relative to nothing and
worst at the endpoints. Reading the same plot by eye is good to maybe 5 %.

**Limits — the script tells you when it hits one:**
- Raster charts (scanned or image-embedded) have no polyline: it exits and
  sends you to `figures --render`.
- Dashed curves are drawn as many short paths; raise `--min-segments` down
  (e.g. `--min-segments 6`) or accept that they fragment.
- Bezier-drawn curves (`c` items) are skipped — only pure polylines match.
- **Axis *units* are not read.** The fit gives you the numbers; the title gives
  you what they mean. Always confirm units on the render (see §2.2).
- Decorative outer boxes register as frames and correctly get refused for lack
  of ticks (MAX31865 p10 frame 0). Frame 1 was the real plot.

---

## 5. Worst case is a PRODUCT of every spread, not the one in the table

A number lifted from a datasheet is a *nominal*. The number that decides whether
the board works is the worst-case stack, and the failure mode is always the same:
**the terms you remembered get multiplied, the term you forgot silently does not.**

For any voltage set by a resistor ratio there are **three** terms, and reviews
routinely carry two:

| term | typical size | where it hides |
|---|---|---|
| reference spread | e.g. MIC29302 V_REF **1.215–1.267 V**, *no typical published* | the electrical table — and a "1.240 V" in the applications section is the **midpoint**, not a spec |
| resistor tolerance | ±1 % each → ±2 % on the ratio | the BOM |
| **resistor tempco** | **±100 ppm/°C** → ±0.65 % each at −40 °C, **±1.3 % on the ratio** | nowhere — it is on the part's own page and nobody opens it |

**Verified cost, 2026-09-22 (stratos2-comms):** the recorded VBAT analysis stacked
the first two and reported +120 mV of margin over the SIM800C's 3.4 V floor. With
tempco over the mission's −40 °C the real figure was **+85 mV**. Same board, same
parts, same arithmetic — one missing multiplicand.

So: **name the temperature range before computing any worst case.** If the board is
bench-only, say so and skip the term deliberately; if it flies, ships, or sits
outdoors, tempco is not optional. The same shape applies to capacitors (X5R loses
50–60 % of C at rated DC bias), to V_F (rises as temperature falls), and to
oscillators.

### 5.1 And ask which side of the window actually hurts

When a part states a *window* rather than a value — SIM800C VBAT is
**3.4–4.4 V, "recommended 4.0 V"** — sitting at the recommended midpoint looks
correct and often is not. Ask what pushes the rail each way and what happens at
each limit. On stratos2-comms **nothing pushes VBAT up**, while crossing the floor
resets the module *mid-transmission*. Ceiling margin had no claimant; floor margin
was the whole mission. Moving the nominal to 4.117 V nearly tripled the floor
margin at no real cost. **Centre the nominal on the consequence, not on the range.**

### 5.2 A passive between two ICs has TWO datasheets

Before re-valuing any component, enumerate every part that constrains it. The
SIM800C's bulk cap is also the MIC29302's compensation:

- MIC29302A §4.1: *"extremely low-ESR capacitors may contribute to instability"*
- SIM800C §4.1: *"C_A = 100 µF tantalum capacitor (ESR = 0.7 Ω)"*

Read alone, a fitted 1.2 Ω tantalum looks like a high-ESR defect and invites a
low-ESR swap — which would oscillate the regulator. Read together, **two in
parallel = 0.6 Ω is a part chosen to satisfy both.** A value that looks wrong
against one datasheet may be the only value that is right against all of them.

## 6. The loop

```bash
S=.claude/scripts

python $S/datasheet.py fetch C118474 --name max31865   # or fetch <url> --name x
python $S/datasheet.py toc max31865                     # bookmarks, if any
python $S/datasheet.py find max31865 --layout           # rank pages by hit density

# numbers — exact, from the text layer
python $S/datasheet.py tables max31865 --pages 5-7 --grep "supply|current"

# figures — crop and LOOK (then Read the PNG)
python $S/datasheet.py figures max31865 --pages 20 --render --dpi 300

# curves — digitize
python $S/datasheet.py curve max31865 --page 10 --frame 1
```

Then encode what you learned as plan JSON and apply it (skill
`datasheet-layout` §4-6).

**Cite the page.** Any spec that reaches a schematic, a net class, or a BOM
decision should carry `<part> p<page>` so the next session can re-check it
without re-reading the whole PDF.
