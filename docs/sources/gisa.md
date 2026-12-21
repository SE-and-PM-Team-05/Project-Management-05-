# Source: GISA (Gewerbeinformationssystem Austria)

Integration note required by REQ-INT-016. Code: `checks/sources/gisa.py`, tests: `tests/test_checks_gisa.py`,
details keys: `docs/sources/register-result-details.md`.

| | |
|---|---|
| **Owner** | Federal Ministry for Economy, Energy and Tourism (BMWET), run by the City of Vienna (SRS reference R9) |
| **Checks** | `inBusinessLicenseRegister` (REQ-FUNC-036). `hasRequiredLicenses` (REQ-FUNC-037) was removed by the customer decision of 03.12.2026 (SCRUM-100) |
| **Applies to** | Austrian partners (`ATU` VAT number or an FN given), as the other Austrian sources (REQ-FUNC-038) |
| **Access** | Public interface V2, stage 2: live SOAP 1.1 call with an API key (operator credential, C8). Env var `GISA_API_KEY` |
| **Endpoint** | `POST https://www.gisa.gv.at/gisa-svc-public/GisaPublicV2.svc/soap` (WSDL: `…/GisaPublicV2.svc?SingleWSDL`) |
| **Freshness** | Live; `dataTimestamp` is the time BizPartnerCheck sent the query that answered last (UTC) |

## API key

Issued on gisa.gv.at after logging in with ID Austria (held by Maryam Salem, SCRUM-20). One valid key per
person: asking for a new one invalidates the old one. **The key expires one year after it was issued**, so
it has to be renewed before November 2027, or the check turns UNKNOWN / SOURCE_UNAVAILABLE with
`error: "INVALID_API_KEY"`. The key goes in the `Apikey` field of every request (not in an HTTP header).

## No search by VAT number

GISA can be searched by FN, company name, association register number or GISA number, but not by VAT number
(interface documentation V2, `SearchPersonJur`). So the check works like the Firmenbuch check:

1. **FN given:** `SearchPersonJur` with `Firmenbuchnummer`, then `GetGewerbeV2` for each GISA number found.
   Every license is listed with its status (`active`, `ended`, `dormant`). At least one active license → TRUE;
   in GISA but none active, or GISA finds nothing at all → FALSE.
   GISA finds licenses, but none under this FN as written here (e.g. `0123456a`; the format is still open) →
   UNKNOWN / NO_DETAILS_FOUND, never FALSE.
2. **No FN:** `SearchPersonJur` with `Name` (the name VIES returned, else the given company name), keeping only
   holders whose name matches by the rules of `nameMatchesVat` (`checks/names.py`). A name match is never
   definite (SRS UC-04, 5c): UNKNOWN / AMBIGUOUS_MATCH with `matchedBy: "name"` and the licenses found, active
   or not. No match → UNKNOWN / NO_DETAILS_FOUND. A name search never gives FALSE.

All searches ask for current entries only (`SearchHistorisch`, `SearchPhonetisch` and `SearchAuslVermittler`
false).

### Every license, read in parallel (SCRUM-100)

The customer decided at the Sprint 3 review (03.12.2026) that BizPartnerCheck lists every license and the user
judges whether they fit the work; a large builder such as PORR Bau GmbH has about 55. Each license is read with
its own `GetGewerbeV2` call (up to 0.83 s live), so:

- **In parallel:** `PARALLEL_DETAILS` (5) calls at a time; 55 licenses take about 10 s instead of 46 s.
- **Within the quota:** GISA allows 200 `GetGewerbeV2` calls per minute per key. `DETAILS_QUOTA` counts the calls
  of the last 60 s, retries included, and makes the next one wait for a free call; a retry without a free call is
  skipped. The count is kept per app process, so each process gets 200 / `WEB_CONCURRENCY` by default; with
  several instances set `GISA_DETAILS_PER_MINUTE` to 200 / (instances × `WEB_CONCURRENCY`) (docs/capacity.md).
- **Fail fast:** as soon as one license can't be read (GISA down, an error answer), the others are not waited for
  and the check is UNKNOWN / SOURCE_UNAVAILABLE at once, so a hanging GISA can't hold a web check for 11 rounds
  of 8 s (review of #85).
- **Each call** gets at most `CALL_BUDGET` (8 s), its one retry included, also when the check has no budget.
- **Web form:** no time budget for GISA (REQ-INT-013); the runner only stops it after `UNBUDGETED_LIMIT`
  (100 s) so a hanging GISA can't hold a gunicorn worker past its 120 s timeout.
- **Synchronous API call:** GISA keeps its 8 s budget. If the licenses can't all be read in time (or the quota
  has no free call in time), the result is UNKNOWN (by FN: NO_DETAILS_FOUND; by name: AMBIGUOUS_MATCH) with
  the licenses listed from the search answer alone, never a TRUE or FALSE from a partial list. A detail call
  that times out right at the deadline counts as "out of time", so an API check can show NO_DETAILS_FOUND when
  GISA is in fact down; the web form, without a budget, shows SOURCE_UNAVAILABLE then. Such a list has
  no `status`, `responsiblePerson` or `activeSince`. Asynchronous API checks (SCRUM-102) will have no GISA
  budget, like the web form.

A name search can find several companies, so each license found by name also names its holder:
`companyRegisterNumber` and `registeredName` (as in the Firmenbuch `candidates`).

## `hasRequiredLicenses` (removed)

Until SCRUM-100 the check compared the active licenses with `requiredLicenseCodes` from the request. The customer
dropped it on 03.12.2026 (REQ-FUNC-037 → W): the user judges the license list instead. `requiredLicenseCodes`
is no longer read (a client that still sends it is not rejected). Requests stored before keep their
`hasRequiredLicenses` result as evidence.

## Response fields used

One GISA entry (`Gewerbe`, with its own GISA number) is one license.

| GISA field (`GetGewerbeV2`) | Used for |
|---|---|
| `Gewerbe/GISAZahl` | `gisaNumber` |
| `BerechtigungDaten/Berechtigung/GewerbeSchluessel` | `licenseCode`, the trade key from GISA's code table (`GetKatalogGewerbeschluessel`) |
| `BerechtigungDaten/Berechtigung/Wortlaut` | `name` |
| `BerechtigungDaten/Berechtigung/RechtswirksamAb` | `activeSince` (date part) |
| `BerechtigungDaten/Berechtigung/EndigungDatum` | `status: "ended"` and `endedOn` if on or before today (Vienna) |
| `BerechtigungDaten/Berechtigung/Ruhend/IstRuhend` | `status: "dormant"` if `true` or `1` (xs:boolean; a dormant license can't be exercised); otherwise `"active"` |
| `GeschaeftsfuehrerDaten/Geschaeftsfuehrer/NatPerson` (also under `Historie`) | `responsiblePerson`: the first manager whose `EndigungDatum` isn't past, in any order |
| `InhaberDaten/Inhaber/NatPerson` | `responsiblePerson` when there is no current manager (the holder exercises it personally) |
| `InhaberDaten/Inhaber/JurPerson/FBNummer`, `Firmenname` (search) | Keeping only hits of the partner's FN or name; `companyRegisterNumber` and `registeredName` of a license found by name |

A person's name is written as GISA has it: titles, first name, family name, then post-nominal titles after a
comma (`Ing. Maria Muster, BSc`).

## People for the risk findings (SCRUM-39)

The responsible person of each license (above) also goes to the person-based risk findings (REQ-FUNC-080,
`checks/findings.py`), with GISA's role: `gewerberechtliche/r Geschäftsführer/in` for a current manager,
`Gewerbeinhaber/in` for a natural person who holds the license and exercises it. Only from a search by FN: licenses
found by name may belong to another company, so their people are dropped. No extra call is made.

## Error cases

Every case below is UNKNOWN / SOURCE_UNAVAILABLE with `details.error` (never FALSE), so a GISA failure can
never look like "no licenses".

| Case | `error` |
|---|---|
| `GISA_API_KEY` not set | `NOT_CONFIGURED` (no call) |
| `Returncode` ERROR with Meldung 300 (key unknown or expired) | `INVALID_API_KEY` |
| Any other `Returncode` ERROR (e.g. 1000, GISA number not found) | `GISA_ERROR` |
| SOAP fault (HTTP 500), not retried | `SOAP_FAULT` |
| Other HTTP error below 500 | `HTTP_<status>` |
| Timeout, network error or HTTP 5xx twice | `TIMEOUT`, `NETWORK_ERROR`, `HTTP_<status>` (one retry, REQ-REL-003) |
| Answer that isn't the expected response, or not XML at all (e.g. an HTML maintenance page with HTTP 200) | `INVALID_RESPONSE` |

## Terms of use

The interface is for checking single persons or businesses only; mass queries (e.g. lists by branch) are not
allowed. Quota per key and minute: 200 `GetGewerbeV2` calls. One check makes one search plus one call per
license, so a large builder uses about 55; `DETAILS_QUOTA` keeps several checks at the same time within the
quota (see "Every license, read in parallel").

## Live lookup (SCRUM-84, 02.12.2026)

Run with the operator's key against the real service (`poc/poc_gisa.py`):

| Request | Answer | Time |
|---|---|---|
| `SearchPersonJur`, FN `88983h` (STRABAG SE, a holding) | no licenses: empty `GewerbeListe`, no `Returncode` → FALSE | 0.5 s |
| `SearchPersonJur`, name "PORR Bau GmbH" | about 55 licenses, every `FBNummer` written `034160k` | 0.9 s |
| `SearchPersonJur`, FN `34160k` (without the leading zero) | the same licenses, `FBNummer` `034160k` | 0.9 s |
| `GetGewerbeV2`, GISA numbers `10323908`, `10377925`, `10385029` | active licenses with codes `503`, `599999`, `4901`, wording, start date and a commercial manager | 0.55–0.83 s each |

What this settled:

- **Request format:** the fields inside `input` go without a namespace (`INPUT_NS = ""`); GISA reads them.
- **No `Returncode` when all is well:** a real answer has no `Returncode` and no `MeldungListe`. Only a
  `Returncode` other than `OK`, or a Meldung 300 (key), counts as GISA_ERROR / INVALID_API_KEY.
- **FN:** GISA finds the company with or without leading zeros, but always writes `FBNummer` with them
  (`034160k`: 6 digits, lowercase check letter, no space), like the Firmenbuch search (SCRUM-80). FNs are compared
  without leading zeros (`same_fn`), so `34160k` and `034160k` are the same; SCRUM-99 makes all sources do this
  the same way.
- **License codes** (`GewerbeSchluessel`) are numbers written as text (`"503"`, `"4901"`).
- **Timing:** a search up to 0.9 s and up to 0.83 s per license. Read one after another, PORR Bau's 55 licenses
  would take about 46 s; this led to the customer decision and the parallel reading of SCRUM-100.
- The answer is UTF-8 (`gemäß`, `§`); a Windows terminal may show those characters wrongly, the data is fine.

## Open points

- The API key expires one year after it was issued (see "API key" above).
- The large-builder test uses a made-up answer in the live format (`tests/fixtures/gisa/README.md`); replace it
  with a recorded one (`python poc/poc_gisa.py 34160k --save tests/fixtures/gisa/many_licenses`).
- The quota is counted per process. If the app ever runs more than one instance, the count has to move to the
  database.
