# Recorded Firmenbuch answers

Real answers of the Firmenbuch web service, recorded on 02.12.2026 for SCRUM-80 (see
`docs/sources/firmenbuch.md`). They hold only public register data, never the API key.

| File | Request | Changes |
|---|---|---|
| `extract_active_88983h.xml` | Extract of FN 88983h (STRABAG SE) | The board members (`FUN`, `PER`: names and birth dates) are removed |
| `extract_deleted_250135x.xml` | Extract of FN 250135x (deleted company) | None |
| `fault_fn_not_found.xml` | Extract of FN 999990z (HTTP 500) | None |
| `fault_fn_invalid.xml` | Extract of FN 999999z, wrong check letter (HTTP 500) | Rebuilt from the logged fault text; same shape as `fault_fn_not_found.xml` |
| `search_strabag.xml` | Search for "STRABAG" | Only 2 of the 64 hits kept (250135x and 088983h) |
