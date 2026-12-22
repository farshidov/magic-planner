# Persian web fonts

Estedad is the active app font. Shabnam and Sahel are bundled alternatives. Vazirmatn remains the existing fallback.

The browser loads two subsets of the original Estedad file to keep each download under 80 KB. The Arabic subset includes Persian and joining controls. The Latin subset contains the remaining characters. Run `python estedad/split.py` from this folder with `fonttools[woff]==4.69.1` to regenerate and check coverage. Keep the matching unicode ranges in `fonts.css` in sync.

| CSS family | Upstream release | Files | Available weights |
| --- | --- | --- | --- |
| Estedad | [8.5](https://github.com/aminabedi68/Estedad/releases/tag/8.5) | Variable WOFF2 | 100-900 |
| Shabnam | [v5.0.1](https://github.com/rastikerdar/shabnam-font/releases/tag/v5.0.1) | Static WOFF2 | 400, 500, 700 |
| Sahel | [v3.4.0](https://github.com/rastikerdar/sahel-font/releases/tag/v3.4.0) | Static WOFF2 | 400, 600, 700, 900 |

All files came from the authors' repositories at the pinned revisions recorded in `sources.json`. Each family includes its original SIL Open Font License; the Shabnam license also identifies its Roboto attribution. Keep those license files when redistributing the assets.

`fonts.css` declares all three families; `index.css` selects Estedad in `--font-sans`. To evaluate another family, change only the first family in that token. The browser requests a font only when text uses it. The build fingerprints WOFF2 asset URLs; no external font CDN is needed.

These are the standard glyph variants: Latin digits remain Latin and Persian digits remain Persian. No forced-digit remapping is applied to dates, times, identifiers, or API data. The upstream Sahel variable file lacks Latin glyphs, so this library uses its complete static files. Estedad has a variable weight axis; Shabnam and Sahel are retained as alternatives rather than described as actively maintained replacements.

`source` in `sources.json` is the exact download URL; `sha256` and `bytes` allow integrity verification. The current app font is a typography change only.
