# Game UI art with the forge loop

Menus and HUDs drawn in CSS or flat vector look generic. Painted parts with live text on top look made for the game. This page is the recipe behind `examples/ui/`: every frame, ribbon, medallion and painted emblem came out of this loop, and every word on screen is real text.

Small functional icons are a separate, hand-authored SVG family. They are never emoji, platform glyphs or painted text. The rules and full-screen audit for that family are below.

## The rules
1. **Painted plates and emblems, not flat CSS.** Thick dark ink with varied weight, a lit side and a shadow side, real material texture (wood grain, brushed metal, glossy liquid, cloth). Functional glyphs use the separate custom SVG family below.
2. **One material language for the whole UI.** Pick two or three materials that belong to your game's world and use them on everything. The example uses chunky dark wood, gold trim with hex studs and rivets, and dripping translucent honey. Write yours down before the first job.
3. **No baked text, ever.** Paint blank plates, ribbons and frames; put live font text on top. Text stays sharp at any resolution, can be translated, and the art is reused across screens. Leave a flat face on every plate big enough for its longest label.
4. **Glow means something.** A soft halo marks what matters (selected, ready, new, rare), never everything at once. Add it in the engine (a tinted drop-shadow or bloom), not in the painting, so one asset serves every state.
5. **States are filters, not repaints.** Locked, disabled or "downed" versions are the same art through a greyscale/darken filter.
6. **Clean cutouts.** No halos, leftover background pockets or faded edges. Check on a magenta background; the forge sheets already use one.
7. **Reuse a small kit.** A card frame, a panel frame, a ribbon, a medallion, a seal and a button cover most screens. Forge these first and build screens from them before forging anything new.
8. **Functional icons are drawn, never typographic.** Every button, tab, resource, cost, cursor, status and popup glyph comes from the project's custom SVG icon set. Never use emoji, platform symbols, font icons or dingbats, text arrows, or Unicode pictographs as an icon, and never leave a raw icon name, emoji or replacement box in user-facing copy as a fallback.

## The job
art-forge-loop in illustration mode. The settings that produced the example kit:

| Setting | Value | Why |
|---|---|---|
| `mode` | `illustration` | painted, not pixel |
| `lora` | 0 | pixel LoRA off |
| `size` | 1024 | detail for edges and drips |
| `out_px` | 512 | export about 2x display size |
| `first_denoise` | 0.75 | keeps the init's silhouette, repaints everything else |
| `max_rounds` | 4 | |
| `bar` | 9.5 | |

**Start from a rough init, never from nothing.** Draw the piece's silhouette and colour blocks in code (an SVG of rectangles, hexes and blobs rasterised to PNG is enough): the frame's proportions, where the gems sit, the empty centre. txt2img invents a new layout every seed; img2img from a mock keeps the layout you need for the screen.

**Style prompt** (adapt the materials to your game):

> chunky stylised game UI ornament painting, thick dark varied ink outlines, painted dark wood planks and brushed gold trim with hex studs, glossy translucent honey dripping from the top edge, warm amber rim light, empty flat dark centre panel, no text, no letters, centred, flat lavender background

Name the empty areas ("empty flat dark centre panel", "blank ribbon face") and say "no text, no letters": the model loves to write gibberish on plates.

## Grade like a UI artist
On top of art-forge-loop's usual bar:
- The flat face is really flat and big enough for its text (no ornament or highlight in the text area).
- Same light direction, ink weight and materials as the rest of the kit; put the new piece next to an approved one on the sheet.
- Symmetric where it should be (frames, buttons). Mirror the better half in an image editor if the model drifts.
- Edges survive downscaling to display size: thin details under 2 px at display size disappear.

## Export and wire in
1. Use `style_export.py` with the target's `asset` path. It restores the original file dimensions and alpha exactly instead of leaving the square style canvas in the game. Review the exported file at its real size.
2. Trim, resize to about 2x display size, quantise to 256 colours if the file budget needs it. Icons should land around 15-25 KB, frames under 50 KB.
3. Frames that must stretch: nine-slice them (CSS `border-image`, or your engine's nine-slice sprite) with the corners and gems outside the stretch zone. Full-bleed frames get `"bleed": true` in the audit target; free-floating icons do not.
4. Live text on the plates; pick one display font for headings and one readable font for body text.
5. Glow and states through engine filters (see rules 4 and 5).

## Functional icons: a custom SVG family

Painted plates give a screen its material. The small repeatable glyphs that tell the player what a control does are a different asset class: author them as one custom SVG family, treat that family as code, and audit every rendered instance.

### Source contract
- **One typed identity set.** Define a literal name/union for every glyph (`cart`, `speaker`, `lensScan`, `soul`). Stage data, shop rows, tabs, cursors and popups store those names, never glyph characters or image paths.
- **One renderer.** Map the typed name to SVG in one component. Do not pass arbitrary strings from content into that renderer. An unknown name is a build/test failure, never a blank icon.
- **Identity on the element.** Give every rendered SVG `data-icon={name}`. Keep the set of known names in one place that the audit can compare against.
- **One drawing grammar.** Use a square viewBox (32×32 is a good default), `fill="none"` on the root, `stroke="currentColor"`, round caps and joins, consistent shoulder/terminals, and no embedded raster text. Use `role="img"` plus a `<title>` (or an equivalent accessible name) only when the glyph carries information; decorative glyphs are hidden from the accessibility tree.
- **No fallback glyphs.** Emoji, platform glyphs, font dingbats, text arrows and Unicode pictographs are not icons. If a glyph is missing, fail loudly. Do not silently replace it with a box, a letter or an emoji.
- **Live text stays live.** Plain words and numbers are text; do not bake labels, prices or icon names into SVG paths. Popup copy is words, not an emoji prefix.

### Carved-wood/lens legibility
- Match the screen's existing material language: heavy outer contours, a lit side, a shadow side and one accent, not a set of unrelated line doodles.
- Set colour by surface, never one hard-coded colour for every context. On a dark carved tile use warm gold linework with a dark drop shadow, not dark brown on dark blue. On parchment use dark brown. On a dark HUD use cream or the current accent. Inside a bright accent plate use near-black.
- Check every glyph on the real background image or render, not on white. Contrast and a shadow are part of the icon, not a finish pass.
- At 32×32, use roughly 2.1–2.4 stroke width for glyphs that render at 18 px or smaller, and 1.8 for 24 px and larger. Thin details under about 2 display pixels disappear.
- Size floors are authored-stage CSS pixels, before any stage scaling: inline beside body text 1.15–1.3em or 15–18 px; currency/cost 15–17 px; shop/header tile 28–32 px; hero counter 44–58 px; pointer/cursor 20–24 px. If the UI scales down, scale the authored floor up rather than shrinking a detailed glyph.
- A tiny icon must be redrawn simpler, not a shrunken illustration. Keep the silhouette readable in one glance and limit small glyphs to a few strong shapes.
- Locked, disabled, online and failing states are opacity/filter states of the same glyph; do not swap in a different unicode character or emoji.

### Prove the icon set across the whole game
Run this before calling an icon system done. A source grep alone is not proof, and a DOM count alone is not proof of legibility.

1. **Source-wide codepoint scan.** Scan every authored source and content file (components, data, CSS `content`, HTML, JSON, localization and copy) with an emoji-aware pattern such as `\p{Extended_Pictographic}|\p{Emoji_Presentation}|\uFE0F|\u20E3`. Require zero findings. Scan icon identities separately for `undefined`, `NaN`, `[object Object]` and raw icon names in visible text.
2. **Full rendered-state sweep.** Load every reachable screen and state: all worlds/stages, every shop tab, upgrades, generators, recruits, lore, loading/menu, banners, complete/trophy, quirk popups and the cursor overlay. Use a dev-only store/route harness for states that are expensive to reach, and click the real next-world/advance controls at least once. Do not ship the harness.
3. **Assert on the rendered DOM, per state.** For every state, fail on:
   - any emoji codepoint in `textContent`, `title`, `aria-label` or `alt`;
   - any `svg[data-icon]` whose name is not in the known set;
   - any SVG with no shape or with a zero/degenerate `getBBox()` (sum of width and height at or below about 0.2);
   - any icon whose rendered box is smaller than its role floor, invisible, `display:none`, `visibility:hidden` or fully transparent;
   - any `role="img"` icon without an accessible title;
   - any visible leaked icon name or `undefined`/`NaN`/object string;
   - any cursor glyph missing after a real pointer move, or showing the wrong world's name;
   - any CSS-backed art icon whose image does not decode to a non-zero natural width.

   Scan text nodes individually; scanning concatenated `innerText` can manufacture a false token from two adjacent labels.
4. **Screenshot every distinct layout family.** Take full-resolution raster screenshots at the game's real viewport, then inspect icon rows and small inline glyphs at 100%. DOM presence does not prove contrast or legibility. If a row is unreadable, fix the glyph, stroke or surface contrast and rerun the whole sweep.
5. **Close with build and console.** A typecheck/production build must pass, a fresh preview reload must show no application errors, and the sweep must have thrown no screen errors. Record the state matrix, counts, zero-issue assertions, build result and screenshots as evidence.

## Prove the kit is consistent (mechanically, then by eye)
One pretty part is not a kit. For every batch, use one guide, one seed family, one denoise and one shared `style_palette` (SKILL.md 2b-batch). Include at least five distinct silhouettes: a frame, a wider panel, a plaque, a medallion and an icon. Then run:

```bash
python <skill>/scripts/style_audit.py work/forge/<job> --out work/forge/<job>/style-audit.json
```

It checks silhouette IoU, edge margin, shared-palette coverage, guide colour distance, and the repeat-run MAE/SSIM tolerances. Palette JS, luma and plate std are diagnostics: a line icon and a filled plaque should not have the same coverage. Inspect the contact sheet too; the gate cannot tell you whether the centre reads as an expensive blank plate.

A line-only sigil keeps its alpha and therefore stays line-only. That is expected. If you want an enamel body, start from a filled silhouette or put a forged plate behind it; do not ask the style pass to invent opaque pixels.

## Check the layout (mechanically, then by eye)
Write a small script for each screen (Playwright for web games, an editor script for engines) that reads element boxes and fails on:
- clipped or overflowing text, or text past a plate's flat face;
- content outside its frame, overlaps, anything drawn over text;
- text closer than about 6 px to a tile edge;
- uneven rows or baselines, mixed heading sizes in one row;
- dead empty bands over about 36 px.

Iterate until it reports zero issues, then look at full-size screenshots yourself. A script finds overlaps; only eyes find "this looks cheap".

## GPU cost on 6 GB
About a minute per 1024 image, two seeds per round, two or three rounds per piece: roughly 4-6 minutes a piece, so a kit of six parts is under an hour. Icons in bulk run well unattended under `/ralph-loop`.
