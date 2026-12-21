# Source: Firmenbuch (Austrian company register)

Integration note required by REQ-INT-016. Code: `checks/sources/firmenbuch.py`, tests:
`tests/test_checks_firmenbuch.py` (recorded answers in `tests/fixtures/firmenbuch/`), details keys:
`docs/sources/register-result-details.md`.

| | |
|---|---|
| **Owner** | Federal Ministry of Justice, open data under IWG/HVD via JustizOnline (SRS reference R8) |
| **Checks** | `inCompanyRegister` (REQ-FUNC-035) |
| **Applies to** | Austrian partners (`ATU` VAT number or an FN given), as the other Austrian sources (REQ-FUNC-038) |
| **Access** | Live SOAP 1.1 call with an API key (operator credential, C8). Env var `FIRMENBUCH_API_KEY`, sent as the `X-API-KEY` header |
| **Endpoint** | `POST https://justizonline.gv.at/jop/api/at.gv.justiz.fbw/ws` (WSDL from the same address) |
| **Freshness** | Live; `dataTimestamp` is the time BizPartnerCheck sent the query that answered last (UTC) |

## API key

Issued on JustizOnline after logging in with ID Austria (held by Maryam Salem, SCRUM-20). The key is read
only from the environment and never logged, stored in a result or committed.

## No search by VAT number

The service has no VAT search: the extract (`AUSZUG_V2_REQUEST`) takes an FN, the search
(`SUCHEFIRMAREQUEST`) a company name. So (customer decision 28.11.2026, SRS v2.11):

1. **FN given:** the extract for that FN. Active → TRUE; deleted, not found or not a valid FN → FALSE.
2. **No FN:** a name search with the name VIES returned, else the given company name, keeping only hits whose
   name matches by the rules of `nameMatchesVat` (`checks/names.py`); then the extract of each hit (status and
   postcode). Several hits are narrowed by the VIES postcode. One active hit → TRUE; several → UNKNOWN /
   AMBIGUOUS_MATCH with `candidates`; none, or only deleted ones → UNKNOWN / NO_DETAILS_FOUND. More than
   `MAX_EXTRACTS` (5) hits → AMBIGUOUS_MATCH without reading extracts. A name search never gives FALSE.

   The extracts of the hits are read **at the same time** (SCRUM-109), so up to 5 calls are in flight for one
   check and the reading takes about as long as the slowest extract, not the sum. Read one after another, PORR
   Bau GmbH's hits did not fit the 8 s budget on 17.12.2026 (`TIMEOUT`, so no FN reached GISA). Each call keeps
   its own retry (REQ-REL-003) and all share the check's deadline. If one extract can't be read in time, the
   whole check is UNKNOWN / SOURCE_UNAVAILABLE: a partial set of extracts never gives TRUE. `candidates` stay in
   the order of the search answer. `dataTimestamp` is the time of the last query that answered.

Requests use `UMFANG` `Kurzinformation` (short extract) and `SUCHBEREICH` `1` (current names), `EXAKTESUCHE`
`false`.

## Response fields used

| Firmenbuch field (`AUSZUG_V2_RESPONSE`) | Used for |
|---|---|
| `FNR` attribute (e.g. `88983 h`) | `companyRegisterNumber`, without spaces and leading zeros (`88983h`) |
| `FIRMA/FI_DKZ02/BEZEICHNUNG` (current entry) | `registeredName`, the lines joined with spaces |
| `FIRMA/FI_DKZ07/RECHTSFORM/TEXT` | `legalForm` (e.g. `Europäische Gesellschaft (SE)`) |
| `FIRMA/FI_DKZ03` (`STRASSE`, `HAUSNUMMER`, `PLZ`, `ORT`) | `registeredAddress` and the postcode for narrowing |
| `MIT_FIRMA_GELOESCHT_DURCH_VNR` attribute on any entry | `status: "deleted"`; the `VOLLZ` with that `VNR` gives `deletedOn` |

A deleted company's short extract has no address and no legal form, so those keys are left out. The search
answer (`SUCHEFIRMARESPONSE/ERGEBNIS`) gives `FNR` (with leading zeros, e.g. `088983h`), `NAME`, `SITZ`,
`RECHTSFORM` and `STATUS` (`gelöscht` or empty), but no postcode.

## People (person-based risk findings, SCRUM-39)

The same short extract also lists the company's functions (`FUN`) and persons (`PER`). `parse_people` in
`checks/sources/firmenbuch.py` reads them for the risk findings (REQ-FUNC-080, `checks/findings.py`):

| Firmenbuch field | Used for |
|---|---|
| `FUN` with `PNR`, `FKENTEXT` (e.g. `Geschäftsführer/in`), else `FKEN` | the role; only current functions (not `AUFRECHT="false"`) |
| `PER` with the same `PNR`, current `PE_DKZ02`: `NAME_FORMATIERT`, else `VORNAME` + `NACHNAME` | the name; a `PER` with only a `BEZEICHNUNG` is a company (e.g. a GmbH as shareholder) and left out |

`PNR` and `FKENTEXT` are read as attributes or as child elements. The date of birth (`GEBURTSDATUM`) is never read
or stored (REQ-COMP-001). The people of the partner reach the findings, but never the check's `details` or the
stored result; only the people of a finding are stored with the request.

Used twice:

1. **Partner:** the extract the check reads anyway (by FN, or the one active match of a name search), so the
   findings add no call. An `AMBIGUOUS_MATCH` gives no people.
2. **Listed companies:** `python manage.py sync_listed_people` reads the extract of every company on the BMF list
   with an FN, once a day after the BMF import, 5 at a time with 15 s per call including the retry
   (`checks/sync.py`). That is about 1,100 extracts a day; check this against the terms of use of the interface
   (open point below).

**To confirm with the operator's key:** the recorded extract `tests/fixtures/firmenbuch/extract_active_88983h.xml`
had its `FUN` and `PER` entries removed, so the tests use made-up entries in the shape described above. Run one live
extract of a GmbH (e.g. `python manage.py shell` → `read_people("88983h", api_key(), time.monotonic() + 8)`) and
check that managers and shareholders come back with their roles; adjust `parse_people` if the names differ.

## Error cases

| Case | Result |
|---|---|
| `FIRMENBUCH_API_KEY` not set | UNKNOWN / SOURCE_UNAVAILABLE, `error: "NOT_CONFIGURED"` (no call) |
| SOAP fault "Firmenbuchnummer existiert nicht" (HTTP 500) | FN lookup: FALSE, no `details`. Name search: that hit is left out |
| SOAP fault "Firmenbuchnummer ist ungültig! (max. 6 Ziffern plus Prüfzeichen)" (HTTP 500), e.g. a wrong check letter | Same as "existiert nicht": such an FN can't be in the register |
| Any other SOAP fault, not retried | UNKNOWN / SOURCE_UNAVAILABLE, `error: "SOAP_FAULT"` (fault text logged) |
| HTTP error below 500 (e.g. 401 for a wrong key) | UNKNOWN / SOURCE_UNAVAILABLE, `error: "HTTP_<status>"` |
| Timeout, network error or HTTP 5xx twice | `TIMEOUT`, `NETWORK_ERROR`, `HTTP_<status>` (one retry, REQ-REL-003) |
| Answer that isn't the expected response element | UNKNOWN / SOURCE_UNAVAILABLE, `error: "INVALID_RESPONSE"` |

## Live lookup (SCRUM-80, 02.12.2026)

Run with the operator's key against the real service:

| Request | Answer | Time |
|---|---|---|
| Search "STRABAG" | 64 hits | 1.1 s |
| Extract `250135x` | deleted company, deleted on 2015-09-24 → FALSE | 0.3 s |
| Extract `88983h` and `088983h` | the same active company (STRABAG SE) → TRUE | 0.6 s |
| Extract `999990z` (valid check letter, not given out) | fault "Firmenbuchnummer existiert nicht" | 0.3 s |
| Extract `999999z` (wrong check letter) | fault "Firmenbuchnummer ist ungültig!" | 0.3 s |
| Adapter, VIES name "STRABAG SE" | TRUE, FN `88983h`, 2 extracts read | 1.9–2.5 s |

So a lookup by FN takes well under a second and a name search with a few hits about 2 s, within the 8 s
budget (REQ-INT-013). The adapter run above read its 2 extracts one after another; since SCRUM-109 they are read
at the same time. A live check of a VAT-only request for PORR Bau GmbH (ATU36891100, FN 34160k) with the
parallel reading is still to be done with the operator's key (SCRUM-109).

## Open points

- `statusText` (e.g. a company in liquidation) isn't filled yet.
- `FUN`/`PER` field names of the people (SCRUM-39) still to be confirmed with a live extract (see above).
- About 1,100 extracts a day for the people of the listed companies: confirm this is within the interface's terms.
- Terms of use of the IWG/HVD interface (attribution, limits) are still to be reviewed and noted here
  (REQ-COMP-004).
