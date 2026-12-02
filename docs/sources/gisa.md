# Source: GISA (Gewerbeinformationssystem Austria)

Integration note required by REQ-INT-016. Code: `checks/sources/gisa.py`, tests: `tests/test_checks_gisa.py`,
details keys: `docs/sources/register-result-details.md`.

| | |
|---|---|
| **Owner** | Federal Ministry for Economy, Energy and Tourism (BMWET), run by the City of Vienna (SRS reference R9) |
| **Checks** | `inBusinessLicenseRegister` (REQ-FUNC-036) and `hasRequiredLicenses` (REQ-FUNC-037, from the same licenses, no further call) |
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
   At least one active license → TRUE; in GISA but none active, or GISA finds nothing at all → FALSE.
   GISA finds licenses, but none under this FN as written here (e.g. `0123456a`; the format is still open) →
   UNKNOWN / NO_DETAILS_FOUND, never FALSE.
2. **No FN:** `SearchPersonJur` with `Name` (the name VIES returned, else the given company name), keeping only
   holders whose name matches by the rules of `nameMatchesVat` (`checks/names.py`). A name match is never
   definite (SRS UC-04, 5c): UNKNOWN / AMBIGUOUS_MATCH with `matchedBy: "name"` and the licenses found. No
   match, or only inactive licenses → UNKNOWN / NO_DETAILS_FOUND. A name search never gives FALSE.

All searches ask for current entries only (`SearchHistorisch`, `SearchPhonetisch` and `SearchAuslVermittler`
false). Each license found is read with its own `GetGewerbeV2` call, one after another. With more than
`MAX_DETAILS` (5, like `MAX_EXTRACTS` for the Firmenbuch) licenses, by FN or by name, none is read, so the
check stays within its 8 s budget (REQ-INT-013): the result is UNKNOWN (by FN: NO_DETAILS_FOUND; by name:
AMBIGUOUS_MATCH), never a TRUE from a partial list, which would also make `hasRequiredLicenses` wrong.

**Exception to "only active licenses are listed":** in that case the licenses are listed from the search
answer alone, so a person can check them. Such a list has no `responsiblePerson` and no `activeSince`, and it
can include dormant licenses, because only `GetGewerbeV2` says whether a license is dormant. Ended licenses
are still left out (the search asks for current entries only).

A name search can find several companies, so each license found by name also names its holder:
`companyRegisterNumber` and `registeredName` (as in the Firmenbuch `candidates`).

## `hasRequiredLicenses`

Decided from the licenses of `inBusinessLicenseRegister`, without another call:

| `inBusinessLicenseRegister` | `requiredLicenseCodes` in the request | `hasRequiredLicenses` |
|---|---|---|
| any | none | NOT_APPLICABLE, no `details` (even when GISA is down) |
| TRUE or FALSE | given | TRUE if every code is among the active licenses' `licenseCode`, else FALSE; `missingLicenseCodes` names the others |
| UNKNOWN | given | UNKNOWN with the same reason (and the same `error` for SOURCE_UNAVAILABLE); no other `details` |

Codes are compared ignoring case and surrounding spaces and repeated as the caller sent them. A dormant or
ended license counts as missing. UNKNOWN stays UNKNOWN, because a license GISA didn't show (a name match,
more than `MAX_DETAILS` licenses, an FN written differently) can't be called missing.

## Response fields used

One GISA entry (`Gewerbe`, with its own GISA number) is one license.

| GISA field (`GetGewerbeV2`) | Used for |
|---|---|
| `Gewerbe/GISAZahl` | `gisaNumber` |
| `BerechtigungDaten/Berechtigung/GewerbeSchluessel` | `licenseCode`, the trade key from GISA's code table (`GetKatalogGewerbeschluessel`) |
| `BerechtigungDaten/Berechtigung/Wortlaut` | `name` |
| `BerechtigungDaten/Berechtigung/RechtswirksamAb` | `activeSince` (date part) |
| `BerechtigungDaten/Berechtigung/EndigungDatum` | Not active if on or before today (Vienna) |
| `BerechtigungDaten/Berechtigung/Ruhend/IstRuhend` | Not active if `true` or `1` (xs:boolean; a dormant license can't be exercised) |
| `GeschaeftsfuehrerDaten/Geschaeftsfuehrer/NatPerson` (also under `Historie`) | `responsiblePerson`: the first manager whose `EndigungDatum` isn't past, in any order |
| `InhaberDaten/Inhaber/NatPerson` | `responsiblePerson` when there is no current manager (the holder exercises it personally) |
| `InhaberDaten/Inhaber/JurPerson/FBNummer`, `Firmenname` (search) | Keeping only hits of the partner's FN or name; `companyRegisterNumber` and `registeredName` of a license found by name |

A person's name is written as GISA has it: titles, first name, family name, then post-nominal titles after a
comma (`Ing. Maria Muster, BSc`).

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
license, so this is far from the limit.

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
- **License codes** (`GewerbeSchluessel`) are numbers written as text (`"503"`, `"4901"`), so a caller passes
  e.g. `requiredLicenseCodes: ["503"]`.
- **Timing:** a search up to 0.9 s and up to 0.83 s per license, so `MAX_DETAILS` stays 5 (about 5 s at most,
  within the 8 s budget with room for one retry). A company with more licenses, like PORR Bau, is UNKNOWN when
  checked by FN, with its licenses listed for a person to check.
- The answer is UTF-8 (`gemäß`, `§`); a Windows terminal may show those characters wrongly, the data is fine.

## Open points

- SCRUM-99: compare FNs the same way in the Firmenbuch, GISA and BMF checks.
- SCRUM-96: GISA runs after the Firmenbuch and uses the FN it found when none is given.
- The API key expires one year after it was issued (see "API key" above).
