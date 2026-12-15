# Source: VIES (EU VAT Information Exchange System)

Integration note required by REQ-INT-016. Code: `checks/sources/vies.py`, name rules: `checks/names.py`.

| | |
|---|---|
| **Owner** | European Commission, DG TAXUD (SRS reference R5) |
| **Checks** | `vatValid` (REQ-FUNC-031), `nameMatchesVat` (REQ-FUNC-032) – both from one call |
| **Applies to** | Every EU VAT number (all member states plus `XI` for Northern Ireland; Greece is `EL`) |
| **Access** | Live HTTPS call, free, no account or key |
| **Endpoint** | `POST https://ec.europa.eu/taxation_customs/vies/rest-api/check-vat-number` |
| **Freshness** | Live; `dataTimestamp` is the time BizPartnerCheck sent the query that answered (UTC) |

## Request

```json
{ "countryCode": "AT", "vatNumber": "U12345678", "requesterMemberStateCode": "AT", "requesterNumber": "U99999999" }
```

The requester is the checking organization's own VAT number (verified at registration). With it, VIES
returns a `requestIdentifier`, its consultation number, which is stored as evidence (REQ-FUNC-050, SCRUM-61).
If VIES rejects the requester (`INVALID_REQUESTER_INFO`), BizPartnerCheck asks once more without it, within
the same 8 s budget, so the check still runs; the result then has no `requestIdentifier`.

VIES wants the country code and the rest of the number separately. BizPartnerCheck normalizes the input
first (`atu 123 456 78` → `ATU12345678`) and splits after the second character.

## At registration (REQ-FUNC-004, SCRUM-52)

The registering organization's own VAT number is checked once, with the same call, budget and retry, without
a requester (`accounts/forms.py`, `verify_own_vat_number`). `valid: false` rejects the registration with a
form error. VIES is asked only after every other form field is valid, so a missing field never waits for
VIES. Every case the table under "Error cases" turns into `SOURCE_UNAVAILABLE` registers the
organization anyway, with `Organization.vat_verified_at` empty ("VAT unverified"); the Super Admin filters for
these under `/admin/` → Organizations. The number is not checked again later, so an unverified organization
may still send a requester VIES rejects.

## Response fields used

| Field | Used for |
|---|---|
| `valid` (boolean; `isValid` is accepted too) | `vatValid` TRUE / FALSE |
| `name` | `nameMatchesVat`; reported as `details.registeredName` |
| `address` | Reported as `vatValid.details.registeredAddress` |
| `requestIdentifier` | Reported and stored as `vatValid.details.requestIdentifier` when not empty (VIES fills it only when a requester VAT number is sent) |
| `actionSucceed`, `errorWrappers[].error`, `userError` | Error detection (see below) |

Some member states (e.g. Germany) never share name or address; VIES then sends `---` or nothing.
BizPartnerCheck treats `---`, an empty string and a missing field the same: `nameMatchesVat` becomes
`UNKNOWN / NO_DETAILS_FOUND`. An invalid number has no name either, so the same applies there.

The company name is optional in a check (SCRUM-93). Without it, `nameMatchesVat` is `NOT_APPLICABLE`: when
VIES answered with a name it is still reported as `details.registeredName`, so the user sees whom the VAT
number belongs to. It stays `NOT_APPLICABLE` when VIES is down or the number is invalid, because there was
nothing to compare in the first place; only `vatValid` becomes `UNKNOWN` or `FALSE` then. The exception is
VIES running past the runner's 8 s budget: then `checks/runner.py` sets both checks to
`UNKNOWN / SOURCE_UNAVAILABLE`, `nameMatchesVat` included.

## Name matching (REQ-FUNC-032, SRS 3.6)

Deterministic, no fuzzy logic. Both names are lower-cased, dots are dropped, other punctuation becomes a
space, one legal-form suffix (GmbH, AG, KG, OG, e.U., GmbH & Co KG, Ltd, SE, …) is removed from the end,
and the results must be identical. The full list and rules are in `checks/names.py`. Not handled on
purpose: umlaut transliteration (`Müller` ≠ `Mueller`), abbreviations, word order.

## Error cases

| Situation | Result | Retry |
|---|---|---|
| Network error, timeout | Both checks `UNKNOWN / SOURCE_UNAVAILABLE` | Once, within the budget |
| HTTP 5xx | Both checks `UNKNOWN / SOURCE_UNAVAILABLE` | Once, within the budget |
| HTTP 4xx | Both checks `UNKNOWN / SOURCE_UNAVAILABLE`; the VIES error code from the body (if any) in `details.error`, otherwise `HTTP_4xx` | No |
| VIES error in the body (`MS_UNAVAILABLE`, `TIMEOUT`, `SERVICE_UNAVAILABLE`, `MS_MAX_CONCURRENT_REQ`, `GLOBAL_MAX_CONCURRENT_REQ`, `INVALID_INPUT`, …) | Both checks `UNKNOWN / SOURCE_UNAVAILABLE`, VIES code in `details.error` | No (SRS counts only network errors and 5xx as transient) |
| Answer without a boolean `valid` | Both checks `UNKNOWN / SOURCE_UNAVAILABLE`, `details.error = INVALID_RESPONSE` | No |

**Time budget:** at most 8 s per check request including the retry (REQ-INT-013, REQ-REL-003). The first
attempt gets half of the time left as its `requests` timeout and the retry gets the rest, less a short margin
(`attempt_timeout` in `checks/sources/http.py`, SCRUM-105). So a stalled first attempt still leaves time for
the retry, and a source that fails both attempts still reports its error code in `details.error`. The runner
(`checks/runner.py`) stops waiting after 8 s in any case, so the API always answers in time.

## Terms of use

VIES is a public EC service for checking VAT numbers of intra-EU trading partners. The EC states that
VIES is a search engine over national databases and that results are not guaranteed; BizPartnerCheck's
disclaimer (REQ-FUNC-048) covers this. There is no published rate limit, but VIES answers with
`MS_MAX_CONCURRENT_REQ` / `GLOBAL_MAX_CONCURRENT_REQ` when overloaded, so we never retry those.

## VAT number formats

Before calling VIES, `accounts/validators.py` (`COUNTRY_FORMATS`) checks that a VAT number has the right
shape for its country (REQ-FUNC-001, REQ-FUNC-031). VIES alone says whether the number exists.

- **Source:** the table "VAT identification number structure" in the VIES FAQ (question 11) of the European
  Commission: <https://ec.europa.eu/taxation_customs/vies/#/faq>. The same page says the Commission does not
  publish the check-digit rules of the member states, so we check only the shape, not check digits.
- **How it was compared (SCRUM-56, 2026-11-24):** the FAQ page is built in the browser and its table could
  not be downloaded as text. Each pattern was compared with copies of the same table, mainly the EUIPO
  document "European Union VAT identification numbers"
  (<https://euipo.europa.eu/tunnel-web/secure/webdav/guest/document_library/Documents/COSME/VAT%20numbers%20EU.pdf>).
  Two patterns differed and were fixed:
  - Spain accepted 9 digits. The table says the first and last character may be letters but not both
    digits, so `ES123456789` is now rejected.
  - Ireland accepted the old format (`IE9S99999L`) with two letters at the end, e.g. `IE1A34567WX`. Only the
    new format (7 digits and 1–2 letters) may end in two letters.
- **Tests:** `tests/test_registration.py` has at least one valid example per country, and a test that the
  examples cover every prefix.

## Open points

- `TODO(SRS):` The endpoint and field names were taken from published descriptions of the VIES REST API;
  the official Swagger file (`ec.europa.eu/assets/taxud/vow-information/swagger_publicVAT.yaml`) could not
  be downloaded while writing this. Check it once and adjust this note if anything differs
  (REQ-POC-001 live demo).
- `TODO(SRS):` Terms-of-use review per REQ-COMP-004 still has to be recorded by the team.
- `TODO(team):` SCRUM-61 sends the checking organization's own VAT number as requester. Confirm in the team
  that this is the number to send (the alternative would be the operator's VAT number).
