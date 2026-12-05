# NPK / IMG format references

`dfo_reader/npk.py` and `dfo_reader/image_decode.py` implement bounded, read-only
NPK indexing and supported IMG decoding. The format and rendering reference is
[HsOjo/PyDnfEx](https://github.com/HsOjo/PyDnfEx), Copyright (C) 2021 hsojo,
licensed under GPL v3. The retrieved reference tree, original license and tree
identifier are retained in `npk/reference/PyDnfEx/`.

Archive entries are resolved from the actual NPK directory, with bounds checks
before reading. Image decoding preserves source image indices, links, offsets,
canvas dimensions and original pixels. Supported cases are defined by the parser
and synthetic regressions in `tests/test_npk.py`; unsupported encodings or malformed
ranges raise explicit errors. IMG index order alone is not an authored animation.

The application does not import or execute the PyDnfEx reference. It does not
write or repack source archives. Tests construct artificial NPK/IMG data in
temporary directories; original client archives and images are not distributed.
