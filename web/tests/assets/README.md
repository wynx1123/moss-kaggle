# Visual test font

`visual-sans.woff2` is a test-only subset of Noto Sans SC, distributed under the included SIL Open Font License. Source: Google Fonts `ofl/notosanssc/NotoSansSC[wght].ttf` (downloaded 2026-12-09). The subset includes printable ASCII and characters used by `web/src` and the visual test fixtures. It does not ship in the application build.

When adding a new character, regenerate with FontTools in an isolated Python environment and review the screenshots. Preserve `OFL.txt` alongside the font. Test CSS injects the font locally; no font CDN is contacted.

Source TTF SHA-256: `a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da`.
