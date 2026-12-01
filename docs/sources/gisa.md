# Source: GISA (Gewerbeinformationssystem Austria)

Integration note required by REQ-INT-016. Code: `checks/sources/gisa.py`, tests: `tests/test_checks_gisa.py`,
details keys: `docs/sources/register-result-details.md`.

| | |
|---|---|
| **Owner** | Federal Ministry for Economy, Energy and Tourism (BMWET), run by the City of Vienna (SRS reference R9) |
| **Checks** | `inBusinessLicenseRegister` (REQ-FUNC-036). `hasRequiredLicenses` (REQ-FUNC-037) follows in SCRUM-82 from the same licenses |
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
   At least one active license → TRUE; in GISA but none active, or not in GISA → FALSE.
2. **No FN:** `SearchPersonJur` with `Name` (the name VIES returned, else the given company name), keeping only
   holders whose name matches by the rules of `nameMatchesVat` (`checks/names.py`). A name match is never
   definite (SRS UC-04, 5c): UNKNOWN / AMBIGUOUS_MATCH with `matchedBy: "name"` and the licenses found. No
   match, or only inactive licenses → UNKNOWN / NO_DETAILS_FOUND. A name search never gives FALSE.

All searches ask for current entries only (`SearchHistorisch`, `SearchPhonetisch` and `SearchAuslVermittler`
false). A name search with more than `MAX_DETAILS` (10) licenses lists them from the search answer alone,
without `responsiblePerson` and `activeSince`, so the check stays within its 8 s budget (REQ-INT-013).

## Response fields used

One GISA entry (`Gewerbe`, with its own GISA number) is one license.

| GISA field (`GetGewerbeV2`) | Used for |
|---|---|
| `Gewerbe/GISAZahl` | `gisaNumber` |
| `BerechtigungDaten/Berechtigung/GewerbeSchluessel` | `licenseCode`, the trade key from GISA's code table (`GetKatalogGewerbeschluessel`) |
| `BerechtigungDaten/Berechtigung/Wortlaut` | `name` |
| `BerechtigungDaten/Berechtigung/RechtswirksamAb` | `activeSince` (date part) |
| `BerechtigungDaten/Berechtigung/EndigungDatum` | Not active if on or before today (Vienna) |
| `BerechtigungDaten/Berechtigung/Ruhend/IstRuhend` | Not active if `true` (a dormant license can't be exercised) |
| `GeschaeftsfuehrerDaten/Geschaeftsfuehrer/NatPerson` | `responsiblePerson`, if the manager's `EndigungDatum` isn't past |
| `InhaberDaten/Inhaber/NatPerson` | `responsiblePerson` when there is no current manager (the holder exercises it personally) |
| `InhaberDaten/Inhaber/JurPerson/FBNummer`, `Firmenname` (search) | Keeping only hits of the partner's FN or name |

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
| Answer that isn't the expected response | `INVALID_RESPONSE` |

## Terms of use

The interface is for checking single persons or businesses only; mass queries (e.g. lists by branch) are not
allowed. Quota per key and minute: 200 `GetGewerbeV2` calls. One check makes one search plus one call per
license, so this is far from the limit.

## Open points (to settle with the first live lookup, SCRUM-84)

- Namespace of the fields inside `input`: sent without a namespace, as the XSD that defines them has no target
  namespace. If GISA ignores the fields, change `INPUT_NS` in `gisa.py`; the SoapUI examples on the BMWET
  page show the exact form.
- How GISA writes an FN in `Firmenbuchnummer` and `FBNummer` (now sent as `123456a`).
- How GISA answers a search without hits (now expected: `Returncode` OK and no `Gewerbe`).
- Replace the made-up values in `tests/test_checks_gisa.py` and in `register-result-details.md` with real ones.
