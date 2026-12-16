# API changelog

Public changelog of the BizPartnerCheck API (`/api/v1`), following semantic versioning (REQ-CM-002,
REQ-INT-010). Newest first. Started with SCRUM-100; SCRUM-47 adds the earlier history and the OpenAPI document.

## Unreleased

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

### Removed

- The `hasRequiredLicenses` check is no longer in the response (REQ-FUNC-037 → W). Read the license list of
  `inBusinessLicenseRegister` instead. Requests stored before keep it.
- The `requiredLicenseCodes` input is no longer read. A request that still sends it is accepted and the field is
  ignored, like any other unknown field.

Removing `hasRequiredLicenses` changes the response, which REQ-CM-002 counts as a breaking change, announced two
weeks ahead. To be decided by the team: the version number of this release and how the customer's decision
covers the announcement.
