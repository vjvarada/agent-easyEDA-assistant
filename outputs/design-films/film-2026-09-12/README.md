# Design films — 2026-09-12

Two 13-second films in the GPT-6 Astra layout: the pcbnew canvas on the left (layer colours, net
names, rat's nest), the 3D board on the right, both redrawn from the same real `.kicad_pcb` for
every frame. Parts fly in block by block, then the copper accretes net class by net class, and the copper
planes pour LAST -- a zone's fill already carries the clearance voids of every trace that crosses
it, so pouring before the routing shows a plane full of holes round copper that is not there yet.

| File | Board | Copper shown |
|---|---|---|
| `stratos2-avionics-design.mp4` | `boards/stratos2-avionics-kicad` (135 parts, 4 layers, 89 nets) | The board's existing routing; the engine has not routed this board yet. Ends 0 connections left. |
| `stratos2-final-frame.png` | — | The film's last frame, as a still: both Constellation Aerospace logos, the board title and the corrected microSD socket, in both panes. |
| `stratos2-avionics-design-vertical.mp4` | same board, same 352 frames | **1080x1920 for a phone** — the same film with the panes STACKED, 2D canvas over 3D board, for mobile/social. `stratos2-final-frame-vertical.png` is its last frame. |

**Re-cut 2026-09-12 21:26** and this is the version to watch (352 frames, 14.7 s, 1920x960). It is the first cut carrying the board's
own silkscreen — both Constellation Aerospace logos, the board title, the connector labels — which had
never been on the rebuilt board at all (a board generated from the plan has no artwork, because the
plan holds none; `easyedaimport_k --graphics-into` transplants it from the EasyEDA replica). The 2D
pane draws them too: a logo is a group of `gr_poly` FILLS, so `boardview_k` fills them rather than
stroking the letter outlines.

The phase order is the order a board is actually MADE: parts placed, copper routed net class by net
class, the planes poured, and the **silkscreen last of all** -- the artwork is held out of BOTH panes
until that final pass, then lands on the finished copper. (The pour is before it and after the routing
for the same reason: a zone's fill already carries the clearance voids of every trace that crosses it,
so pouring early shows a plane full of holes round copper that has not been drawn yet.)

The bottom-side wordmark is in its right place here for the first time. KiCad's EasyEDA importer
misplaces a ROTATED logo -- it mirrors the y component about the image's anchor, which put that
wordmark 5.0 mm off the top board edge -- so `--graphics-into` now rebuilds every logo from the `.epro`
archive, with the un-rotated ones as the check (they reproduce the importer's own output to 0.0002 mm).
See `knowledge/kicad-semantics.md` E11.13. It also carries the corrected microSD 3D model (see
`outputs/stratos2-avionics-kicad/silk-and-3d-2026-09-12/`).
| `n600-fan-controller-design.mp4` | `boards/n600-kicad` (47 parts, 4 layers) | The engine's own: drawn power copper first, then Freerouting's thin branches. Ends with 8 connections left at the controller. |

1920x960 (the vertical cut 1080x1920), H.264, 24 fps (Stratos 2: 352 frames, 14.7 s; n600: 320, cut
before the pour-last and auto-fit changes). Regenerate the vertical one with
`designfilm_k.py --layout tall` -- stacked, the caption takes its own strip above the panes rather
than overlaying the artwork, and may use the full width, neither of which is true side by side. Play with any video player; on Windows, `start <file>` from a shell opens the default one.

The 3D camera zoom is fitted, not guessed: `--zoom auto` (the default) renders a probe, measures how
much of the pane the board actually covers -- models included, since the connectors overhang the
outline -- and scales to `--fit` (0.94). kicad-cli frames its camera on the board alone, so a fixed
zoom that suits the outline still cuts off an overhanging connector.

Regenerate:

```
python .claude/scripts/designfilm_k.py --board stratos2-avionics-kicad --zoom 0.8 \
       --caption "Stratos 2 avionics" --out .tmp/stratos2-design.mp4
python .claude/scripts/designfilm_k.py --board n600-kicad --zoom 0.9 \
       --caption "n600 fan controller" --out .tmp/n600-design.mp4
```

The 3D half only shows copper because each frame board carries a stackup whose solder mask is
translucent (`--mask-color`, default `#20202050`); with an opaque mask the right-hand pane barely
changes while the router works. The 3D bodies are only in the right place because
`model3d_k.py` measured and corrected every footprint's `(model ...)` offset first — see
`knowledge/kicad-semantics.md` E11.
