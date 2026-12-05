# Third-party notices — DFO Reader 0.6.6

The application is distributed under **GNU GPL version 3 only**; see
`LICENSE.txt`. Original upstream notices and license texts are retained under
`licenses/` and in the corresponding third-party source bundle.

## Application format references

| Component | Origin and scope | License and retained material |
|---|---|---|
| PyDnfEx | [HsOjo/PyDnfEx](https://github.com/HsOjo/PyDnfEx), Copyright (C) 2021 hsojo; NPK/IMG format and rendering reference | GPL v3. The retrieved reference source and unchanged license are in `research/npk/reference/PyDnfEx/`; `SOURCE.json` identifies the source tree. The Reader implementations conservatively declare GPL-3.0-only. |
| PVF/ANI reference and independent fixtures | [NeroBlackstone/dfo-npk-extractor-bun](https://github.com/NeroBlackstone/dfo-npk-extractor-bun) | MIT. The original notice is retained in `research/pvf-reference-MIT-LICENSE.txt` and `research/pvf_LICENSE`; relevant TypeScript reference files and the independent artificial PVF/ANI fixtures are included. |

The application does not execute the reference programs or game Squirrel
scripts. No unlicensed whole source tree or proprietary extractor binary is
bundled. Format references explain supported cases, not full native-engine
compatibility.

## Bundled runtime and Python packages

| Actual component | License information from the bundled distribution | Complete notices |
|---|---|---|
| CPython 3.12.10, Windows embeddable x64 | Python Software Foundation License v2 and historical notices | `runtime/LICENSE.txt` in the portable package; copied under `licenses/` for source distributions. Official binary provenance is recorded in `research/runtime-source.json`. |
| PySide6 Essentials 6.8.3 and Shiboken6 6.8.3 | Wheel metadata offers `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` | Original installed metadata and notices remain under `vendor/`; full GNU/Qt notices, attribution and source information are under `licenses/`. No commercial Qt license is claimed. |
| Qt 6.8.3 libraries, tools and plugins included by PySide6 Essentials | Qt modules have their own LGPL/GPL choices and exceptions; third-party components retain their terms | The separate source bundle contains versioned source archives with original build files and notices. `licenses/qt-notice-index.json` indexes extracted notices by their original paths. |
| Pillow 11.3.0 | MIT-CMU, as declared by the installed `License-Expression`, plus bundled-library terms | Complete installed notice collection is retained in `vendor/pillow-11.3.0.dist-info/licenses/LICENSE` and copied under `licenses/`. |
| NumPy 2.2.6 | BSD-3-Clause for NumPy, plus bundled-library notices | Complete installed license and additional random-number/masked-array notices are retained in `vendor/` and copied under `licenses/`. |

Pillow's complete notice collection includes the applicable JPEG, TIFF, PNG,
WebP, FreeType, HarfBuzz, Raqm, Little CMS and other notices present in this wheel.
NumPy's collection includes OpenBLAS, LAPACK and GCC runtime terms; the relevant
GCC code is covered by GPL v3 with the GCC Runtime Library Exception 3.1. This
does not relabel the entire NumPy wheel as GPL.

CPython also includes support libraries and Microsoft runtime DLLs. Their
original distribution files are kept unchanged. Additional notices and versioned
source pointers are recorded in `licenses/runtime-component-notices.json` and
`licenses/source-manifest.json`.

## Source availability and replacement

The Release provides `dfo-reader-v0.6.6-source.zip` and
`dfo-reader-v0.6.6-third-party-sources.zip` alongside the portable package.
`licenses/source-manifest.json` records component versions, source URLs, archive
sizes, SHA-256 values and their verification levels. Upstream archives remain
unchanged within the source bundle.

Qt/PySide libraries are dynamically loaded files under `vendor/`. Compatible
libraries may be replaced, and the application imposes no restriction on reverse
engineering for debugging modifications to LGPL components. Rebuilding Qt or
other third-party libraries requires the upstream Windows toolchains and build
dependencies documented in their source trees.

When redistributing portable binaries, preserve all applicable notices and
provide equivalent access to the matching application and third-party sources.
The short `LicenseRef-Qt-Commercial.txt` wheel file is not a substitute for the
complete open-source license texts.

## Game assets, public references, artwork and fonts

The Reader can read an optional job/skill catalog from the user's existing
`ImagePacks2/数据列表` files. Its recorded source is
[DFO World Wiki](https://wiki.dfo-world.com/), with page URLs, revision IDs,
timestamps and attribution shown where available. The catalog metadata records
[CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/); that content
is separate from the application GPL. Verified native icon mappings and
attributed Wiki references are identified separately in the interface.

Original game NPK, IMG, PVF, REP and BK2 files, decompressed game payloads,
original catalogs/databases, Wiki images/pages, user screenshots and runtime
caches are not included. The tiny `research/pvf_fixture.pvf` and
`research/pvf_fixture.ani` files are independent artificial fixtures supplied with
the MIT reference, not client assets. Other test fixtures are generated by the
tests themselves.

The pot artwork in `assets/` is the user's specifically selected release icon.
It is distributed as PNG/ICO branding, without the original screenshot. The
application GPL does not grant rights to game artwork or trademarks, which remain
with their respective holders. Windows fonts are loaded from the installed
operating system and are not bundled.
