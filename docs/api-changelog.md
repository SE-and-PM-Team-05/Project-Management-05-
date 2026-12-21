# API changelog

Public changelog of the BizPartnerCheck API (`/api/v1`), following semantic versioning (REQ-CM-002,
REQ-INT-010). Newest first. README.md, "API", explains each route and links the full API description.

Until the MVP demo (17.12.2026) the API was in development: the 0.x versions below were assigned afterwards, one per
sprint, and list the changes a client would notice, with the pull requests (#) that made them.

## 1.1.0 – Sprint 5 (17.12.2026–14.01.2027)

### Added

- `findings` in the answer of `POST /api/v1/checks` and `GET /api/v1/checks/{id}` (SCRUM-39, REQ-FUNC-080,
  REQ-FUNC-082): people behind the partner (Firmenbuch managers and shareholders, GISA license holders) who are also
  linked to a company on the BMF list of sham companies, each with name, role and evidence. Separate from `checks`,
  never a score and never part of `allChecksPassed`. `[]` when none were found; missing on requests stored before.
  Matched by name only (`evidence.matchedBy: "name"`), so a person decides whether it is the same person.

Adding a field is backwards compatible (REQ-CM-002).

## 1.0.0 – MVP demo (17.12.2026)

Customer decision at the Sprint 3 review, 03.12.2026 (SCRUM-100, SRS v2.16):

### Changed

- `inBusinessLicenseRegister` lists **every** license of the partner, not only the active ones. Each license has
  a new `status` (`"active"`, `"ended"` or `"dormant"`) and, for an ended one, `endedOn`. The result is still
  TRUE when at least one license is active. FALSE now comes with the ended and dormant licenses listed instead
  of an empty list. A name match whose licenses are all inactive is UNKNOWN / AMBIGUOUS_MATCH with the list,
  instead of NO_DETAILS_FOUND.
- A synchronous call keeps GISA's 8 s budget. A company with more licenses than can be read in that time is
  UNKNOWN / NO_DETAILS_FOUND with the licenses listed from GISA's search answer, as before for more than 5
  licenses; smaller companies with more than 5 licenses now get TRUE or FALSE.

### Added

- `GET /api/v1/openapi.json`: this API's OpenAPI 3.1 description (SCRUM-47). Needs a token or login.

### Removed

- The `hasRequiredLicenses` check is no longer in the response (REQ-FUNC-037 → W). Read the license list of
  `inBusinessLicenseRegister` instead. Requests stored before keep it.
- The `requiredLicenseCodes` input is no longer read. A request that still sends it is accepted and the field is
  ignored, like any other unknown field.

Removing `hasRequiredLicenses` changes the response, which REQ-CM-002 counts as a breaking change, announced two
weeks ahead. Decided by the product owner (review of #85, 16.12.2026): this is release 1.0.0, the first version a
client uses. There is no external API client yet, and the customer asked for the removal himself at the Sprint 3
review (03.12.2026), which covers the announcement.

## 0.4.0 – Sprint 4 so far (03.12.–16.12.2026)

### Added

- `GET /api/v1/health`: status of the database and the sources, public (#67, SCRUM-37).
- Error messages in German for German browsers and `Accept-Language: de`; codes stay in English (#72, SCRUM-36).
- Six error messages say how to fix the input (#73, SCRUM-104).

### Changed

- The sources run in a chain: VIES first, the Firmenbuch after it, BMF and GISA last, HFU alongside. Without an
  FN, the Firmenbuch is searched by the name VIES returned and GISA by the FN the Firmenbuch found, so a VAT number
  alone is enough for most Austrian partners. A synchronous call takes at most about 24 s when every source fails
  (#70, SCRUM-96).
- An FN is the same with or without leading zeros (`088983h` = `88983h`) in every source (#71, SCRUM-99).
- A source's first attempt gets half of its 8 s budget, so the retry still fits (#81, SCRUM-105).
- Every call under `/api/` is recorded in the organization's audit log; nothing in the answers changes (#77,
  SCRUM-34).

## 0.3.0 – Sprint 3 (19.11.–03.12.2026)

### Added

- `inCompanyRegister` (Firmenbuch, #50, SCRUM-77) and `inBusinessLicenseRegister` with `hasRequiredLicenses` and
  the `requiredLicenseCodes` input (GISA, #55, #58, SCRUM-81, SCRUM-82; removed again in the next release).
- `allChecksPassed` in every check response, stored with the request (#42, SCRUM-87).
- The legal `disclaimer` in every check response (#43, SCRUM-88).
- `Accept: text/html` returns the same result as a printable page (#44, SCRUM-86).
- `GET /api/v1/checks`: every stored check as one report, with filters (#60, SCRUM-91). Unknown parameters and
  invalid values are 400 `INVALID_INPUT` (#63, SCRUM-98).
- `GET /api/v1/checks/{id}`: one stored check. Request Users see only their own checks (#61, SCRUM-92).

### Changed

- `companyName` is optional: without it `nameMatchesVat` is NOT_APPLICABLE (#40, SCRUM-93).
- VAT number formats follow the VIES structure table for every member state (#46, SCRUM-56).
- **Rate limit:** 30 checks per minute per user, over all tokens and the web form, instead of 200 requests per
  minute per token; other routes are not limited (#53, SCRUM-94).

## 0.2.0 – Sprint 2 (05.11.–19.11.2026)

### Added

- API tokens: `GET` and `POST /api/v1/tokens`, `DELETE /api/v1/tokens/{id}` (#11, SCRUM-70, SCRUM-72), and
  `Authorization: Bearer <token>` on every API call (#26, SCRUM-71).
- `listedAsFakeCompany` from the daily BMF sync, with `stale` when the list is older than 48 h (#19, #20, SCRUM-65,
  SCRUM-66), and `onHfuList` (HFU, #14, SCRUM-50).
- Every accepted check is stored as immutable evidence; `requestId` is its ID (#17, #23, SCRUM-61, SCRUM-62).
- Rate limit of 200 requests per minute per token, with `X-RateLimit-*` headers and 429 (#31, SCRUM-73).

### Changed

- The sources run in parallel, each within 8 s including one retry (#16, SCRUM-60).

## 0.1.0 – Sprint 1 (22.10.–05.11.2026)

### Added

- `POST /api/v1/checks` with a web session: `vatValid` and `nameMatchesVat` from VIES, and the error format
  `{"error": {"code", "message", "fields"}}` (#3, SCRUM-24).
