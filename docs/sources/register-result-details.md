# Result details: Firmenbuch and GISA checks

Agreed format of the `details` object for the three register checks built in Sprint 3. The adapters fill it
(Antonia: SCRUM-43, Maryam: SCRUM-44) and the HTML result page shows it (Luka: SCRUM-45). Every check result
already has the fixed fields `check`, `result`, `reason`, `source` and `dataTimestamp` (`checks/results.py`,
REQ-FUNC-045); this page only covers `details`.

Change this page in a pull request before changing the keys in code, so all three stay in step.

## Rules (same as the existing VIES, BMF and HFU checks)

- Keys are camelCase English; values are copied from the register as they are (no translation).
- Empty strings and missing values are left out, as in `entry_details` in `checks/sources/bmf.py`. The one
  exception is the lists named on this page (`licenses`, `requiredLicenseCodes`, `missingLicenseCodes`): they
  are always included when the table says so, even when empty, because an empty list is itself the answer.
- Dates are ISO 8601 (`2026-11-19`).
- The FN is called `companyRegisterNumber`, as in the check input and the BMF check, written like the input
  stores it: no spaces, lowercase check letter, no "FN" prefix (`123456a`). The Firmenbuch check also leaves
  out leading zeros, as the register's extract does (`88983h`, not `088983h`; SCRUM-80).
- Why a result is UNKNOWN goes in `reason` (SOURCE_UNAVAILABLE, AMBIGUOUS_MATCH, NO_DETAILS_FOUND), not in `details`.
- NOT_APPLICABLE results have no `details`.
- UNKNOWN / SOURCE_UNAVAILABLE: `details` holds only `error`, a short language-neutral code such as `"TIMEOUT"`,
  `"HTTP_500"` or `"NOT_CONFIGURED"` (`SourceAdapter.unavailable` in `checks/sources/base.py`, the same for every
  source). The runner writes the same field when it gives up on a source itself (`checks/runner.py`): `"TIMEOUT"`
  when the source is still running at the end of its budget, `"ADAPTER_ERROR"` when the adapter raised an
  exception. `details` is empty only for a check the adapter declared but returned no result for.

## `inCompanyRegister` (Firmenbuch, REQ-FUNC-035)

| Key | Type | When | Example |
|---|---|---|---|
| `companyRegisterNumber` | string | found | `"123456a"` |
| `registeredName` | string | found | `"Muster Bau GmbH"` |
| `legalForm` | string | found | `"GmbH"` |
| `registeredAddress` | string | found, if the register has it | `"Hauptstraße 1, 1010 Wien"` |
| `status` | `"active"` or `"deleted"` | found | `"active"` |
| `deletedOn` | date | only when `status` is `"deleted"` | `"2025-03-31"` |
| `matchedBy` | `"companyRegisterNumber"`, `"viesName"` or `"name"` | found | `"viesName"` |
| `candidates` | list of `{companyRegisterNumber, registeredName, legalForm}` | only for UNKNOWN / AMBIGUOUS_MATCH | see below |

- The Firmenbuch cannot be searched by VAT number (customer decision 28.11.2026, SRS v2.11). Without an FN it is
  searched by the name VIES returns for the VAT number (`matchedBy: "viesName"`), or by the given company name if
  VIES returned none (`matchedBy: "name"`).
- TRUE: found and `status` is `"active"`.
- FALSE: only when searched by FN: found and `"deleted"`, or not found. When nothing is found, `details` is empty.
- A search by name never gives FALSE. If several companies match, only those with the postcode VIES returns are
  kept, unless none has it. Then exactly one active match: TRUE. Several left: UNKNOWN / AMBIGUOUS_MATCH with
  `candidates`. Only deleted matches, or no match: UNKNOWN / NO_DETAILS_FOUND, no `details`.
- `status` has only these two values. Any other state the register reports (for example a company in
  liquidation) is still a registration, so `status` is `"active"` and the register's own wording goes in
  `statusText` (string, only in that case).
- Firmenbuch unavailable: UNKNOWN / SOURCE_UNAVAILABLE, `details` only `error` (see the rules above).

## `inBusinessLicenseRegister` (GISA, REQ-FUNC-036)

| Key | Type | When | Example |
|---|---|---|---|
| `licenses` | list of licenses (below) | always for TRUE and FALSE | |
| `matchedBy` | `"companyRegisterNumber"` or `"name"` | partner found in GISA | `"companyRegisterNumber"` |

Each license (only active licenses are listed):

| Key | Type | Example |
|---|---|---|
| `gisaNumber` | string | `"10323908"` |
| `licenseCode` | string, GISA's trade key (`GewerbeSchluessel`), the code a caller passes in `requiredLicenseCodes` | `"503"` |
| `name` | string, the license wording from GISA | `"Brunnenmeister gemäß § 100 GewO 1994 idgF"` |
| `responsiblePerson` | string | `"Maria Muster"` |
| `activeSince` | date | `"1991-05-14"` |
| `companyRegisterNumber` | string, the holder's FN; only when `matchedBy` is `"name"` | `"123456a"` |
| `registeredName` | string, the holder's name in GISA; only when `matchedBy` is `"name"` | `"Muster Bau GmbH"` |

Only active licenses are listed, with one exception: with more than 5 licenses, the result is UNKNOWN and they
are listed from GISA's search answer alone, without `responsiblePerson` and `activeSince`, and dormant ones
can't be left out (`docs/sources/gisa.md`).

- GISA cannot be searched by VAT number, only by FN, name or GISA number (GISA interface V2,
  `SearchPersonJur`). With an FN it is searched by FN (`matchedBy: "companyRegisterNumber"`); without one, by
  the name VIES returns, else by the given company name (`matchedBy: "name"`), as for the Firmenbuch.
- TRUE: at least one active license (not ended, not dormant). FALSE, only when searched by FN: `licenses` is
  `[]`; if GISA finds nothing at all, `matchedBy` is left out. GISA finds licenses, but none under this FN as
  written: UNKNOWN / NO_DETAILS_FOUND, no `details`. More than 5 licenses: UNKNOWN / NO_DETAILS_FOUND with
  `matchedBy` and `licenses` (see the exception above).
- `responsiblePerson` is the current commercial manager (gewerberechtlicher Geschäftsführer), else the holder
  if it is a natural person; left out if there is neither.
- A match by name only is never definite (SRS UC-04, 5c): the result is UNKNOWN / AMBIGUOUS_MATCH with
  `matchedBy: "name"` and the licenses found, so a person can judge. No match, or only inactive licenses:
  UNKNOWN / NO_DETAILS_FOUND, no `details`.
- GISA unavailable: UNKNOWN / SOURCE_UNAVAILABLE, `details` only `error` (see the rules above); `hasRequiredLicenses` is
  then UNKNOWN too.

## `hasRequiredLicenses` (GISA, REQ-FUNC-037)

| Key | Type | When | Example |
|---|---|---|---|
| `requiredLicenseCodes` | list of strings, as the caller sent them | TRUE and FALSE | `["503", "4901"]` |
| `missingLicenseCodes` | list of strings | TRUE (`[]`) and FALSE | `["4901"]` |

- TRUE: `missingLicenseCodes` is `[]`. FALSE: it names the missing codes. Without `requiredLicenseCodes` in
  the request the check is NOT_APPLICABLE.
- UNKNOWN when `inBusinessLicenseRegister` is UNKNOWN, with the same reason and no other `details` (a license GISA
  didn't show can't be called missing). Without `requiredLicenseCodes` it stays NOT_APPLICABLE, even then.
- Codes are compared ignoring case and surrounding spaces; `requiredLicenseCodes` and `missingLicenseCodes`
  repeat the codes exactly as the caller sent them. Which codes count as "necessary" stays the caller's choice
  (SRS OD-03).

## Example

The `checks` entries for an active Austrian company checked with one required license it doesn't hold. Luka can
use this as test data for the result page before the adapters exist.

```json
[
  {
    "check": "inCompanyRegister", "result": "TRUE", "source": "Firmenbuch",
    "dataTimestamp": "2026-11-19T09:42:12Z",
    "details": {
      "companyRegisterNumber": "123456a", "registeredName": "Muster Bau GmbH", "legalForm": "GmbH",
      "registeredAddress": "Hauptstraße 1, 1010 Wien", "status": "active", "matchedBy": "viesName"
    }
  },
  {
    "check": "inBusinessLicenseRegister", "result": "TRUE", "source": "GISA",
    "dataTimestamp": "2026-11-19T09:42:13Z",
    "details": {
      "matchedBy": "companyRegisterNumber",
      "licenses": [
        { "gisaNumber": "10323908", "licenseCode": "503", "name": "Brunnenmeister gemäß § 100 GewO 1994 idgF",
          "responsiblePerson": "Maria Muster", "activeSince": "1991-05-14" }
      ]
    }
  },
  {
    "check": "hasRequiredLicenses", "result": "FALSE", "source": "GISA",
    "dataTimestamp": "2026-11-19T09:42:13Z",
    "details": { "requiredLicenseCodes": ["503", "4901"], "missingLicenseCodes": ["4901"] }
  }
]
```

## Open points

- The Firmenbuch keys are confirmed with live answers (SCRUM-80, 02.12.2026); the register field each key
  comes from is listed in `docs/sources/firmenbuch.md`.
- The GISA keys are confirmed with live answers (SCRUM-84, 02.12.2026); the register field each key comes from
  is listed in `docs/sources/gisa.md`. The GISA number, license code, wording and date in the example are real
  (a PORR Bau GmbH license); `responsiblePerson` stays made up, so no real person's name is kept here.
- Decided (team, SCRUM-44, SRS v2.15): when no FN is given, GISA runs after the Firmenbuch and searches by the FN
  the Firmenbuch found, as the BMF check does; `matchedBy` is then `"companyRegisterNumber"`. This is built in the
  runner change SCRUM-96. Until then GISA searches by the given FN, else by name. The example above shows the
  result after SCRUM-96.
