# GISA answers for the tests

Each folder holds the answers of one lookup by FN, in the files `poc/poc_gisa.py --save <folder>` writes:
`search.xml` is the `SearchPersonJur` answer and `details_<GISA number>.xml` the `GetGewerbeV2` answer for each
license. `tests/test_checks_gisa.py` answers every call from these files by its GISA number, so the licenses can
be read in parallel in any order. They never hold the API key.

| Folder | Lookup | Source |
|---|---|---|
| `many_licenses` | FN 12345a, "Muster Großbau GmbH", 55 licenses: 50 active, 3 ended, 2 dormant | Made up in the shape of the live answers of 02.12.2026 (SCRUM-84): no Returncode, FN written with a leading zero. To be replaced by a recorded large builder (`python poc/poc_gisa.py 34160k --save tests/fixtures/gisa/many_licenses`, then adjust the counts in the test) |
