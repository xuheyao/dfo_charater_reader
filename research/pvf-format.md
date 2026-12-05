# PVF / ANI format references

`dfo_reader/pvf.py` provides a bounded, read-only reader for the supported legacy
PVF structure, supported binary ANI records and explicit text ANI references.
The principal reusable reference is
[NeroBlackstone/dfo-npk-extractor-bun](https://github.com/NeroBlackstone/dfo-npk-extractor-bun),
under the original MIT notice retained as `pvf-reference-MIT-LICENSE.txt` and
`pvf_LICENSE`.

The retained `pvf_src_pvf_reader.ts`,
`pvf_src_pvf_decoders_ani-binary.ts`, `pvf_ani-json-spec.md`, fixture generator
and reference tests document that source. The 298-byte `pvf_fixture.pvf` and
652-byte `pvf_fixture.ani` are independent artificial fixtures from that reference,
used by `tests/test_pvf.py`; they are not game-client files.

The legacy PVF reader expects a 0x24-byte UUID field. A client file that does not
match the supported format remains unsupported; successful fixture decoding
does not establish current-client PVF compatibility. The application never
executes game scripts. It does not infer missing skill trees, native K positions,
dynamic script branches or native choreography from filename/list order.

ANI author timing, REP observed ticks, preview pacing and user-authored duration
remain separate. Only parameters actually parsed from supported sources are
treated as source values; unknown source timing stays unknown.
