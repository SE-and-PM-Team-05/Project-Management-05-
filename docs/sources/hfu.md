# Source: HFU list (ÖGK, Haftungsfreistellung)

Integration note required by REQ-INT-016. Code: `checks/sources/hfu.py`, tests: `tests/test_checks_hfu.py`.
Background: spike SCRUM-19 (Jira comments of 04.11. and 18.11.2026) and SCRUM-50.

| | |
|---|---|
| **Owner** | Österreichische Gesundheitskasse (ÖGK), run by its Dienstleistungszentrum Auftraggeberhaftung (DLZ-AGH) (SRS reference R7). Reported in results as source `OEGK` |
| **Checks** | `onHfuList` (REQ-FUNC-034). Informational: being unlisted is normal, so it never counts towards `allChecksPassed` (REQ-FUNC-047) |
| **Applies to** | Austrian VAT numbers (`ATU…`) only, because the service is searched by VAT number; every other partner gets NOT_APPLICABLE, also with an FN (REQ-FUNC-038) |
| **Access** | Live SOAP 1.1 call for every check, free, no account or key (C8). Interface documentation version 3.0 |
| **Endpoint** | `POST https://www.sozialversicherung.at/agh-ws-prod/DienstgeberAbfrageWS_3_0` (WSDL: `…?wsdl`), header `SOAPAction: ""` |
| **Freshness** | Live, for the day asked about (`stichtag`, today in Vienna); `dataTimestamp` is the time BizPartnerCheck sent the query (UTC) |

## Why a live query and not a daily list (REQ-FUNC-071)

The spike (SCRUM-19) found no full-list download in the interface documentation: the service answers queries
for up to 50 companies per request, by employer number (DGNR), social-insurance number (VSNR) or VAT number
(UID). So the list is asked live for each check, which is also the moment that matters for the contractor's
liability, and no copy of the national list is stored. A request to DLZ-AGH about a full-list export was sent on
04.11.2026 (OD-05).

## Request

```xml
<dienstgeberAbfragen xmlns="http://AGHExternWS_3_0.extern_3_0.ws.agh.noegkk.sozvers.at/">
  <uidAuftraggeber xmlns="">ATU99999999</uidAuftraggeber>   <!-- who asks: the checking organization -->
  <stichtag xmlns="">2026-12-16</stichtag>                  <!-- the day asked about, today in Vienna -->
  <auftragnehmerRQ xmlns=""><uidAuftragnehmer>ATU12345678</uidAuftragnehmer></auftragnehmerRQ>  <!-- the partner -->
</dienstgeberAbfragen>
```

Every request must name the **asking company** (`uidAuftraggeber`); the service records the query under it.
BizPartnerCheck sends the checking organization's own VAT number, given at registration (REQ-FUNC-001). Only
the top-level elements are in the service namespace; their children have none (WSDL). One partner per request.

## Response fields used

| HFU field | Used for |
|---|---|
| `hfuListeDgJN` | Listed as an employer (`J` or `N`) |
| `hfuListeEpuJN` | Listed as a one-person company (`J` or `N`) |

Listed on either list → TRUE: the contractor is freed from liability and pays in full. Listed on neither →
FALSE: part of the payment must be withheld. `details` holds `stichtag` and `withholdingApplies` (the opposite of
the result), e.g. `{"stichtag": "2026-12-16", "withholdingApplies": true}`. A flag other than `J` or `N`, or a
missing one, is an invalid answer, never FALSE.

## Error cases

Every case is UNKNOWN / SOURCE_UNAVAILABLE with `details.error` and still with `stichtag`, so a person sees which
day could not be checked (SCRUM-50). It never turns into "not listed".

| Case | `error` |
|---|---|
| The checking organization has no VAT number to send (no query) | `MISSING_ORGANIZATION_UID` |
| SOAP fault, not retried (the service rejected the request) | `SOAP_FAULT` |
| HTTP 4xx, not retried | `HTTP_<status>` |
| Timeout, network error or HTTP 5xx twice | `TIMEOUT`, `NETWORK_ERROR`, `HTTP_<status>` (one retry within the 8 s budget, the first attempt gets half of it, REQ-REL-003, SCRUM-105) |
| Answer that isn't XML or has no valid `J`/`N` flags, twice | `INVALID_RESPONSE` |

## Terms of use

The service is free and needs no registration. Each query is recorded under the asking company's number, so
BizPartnerCheck only ever sends the checking organization's own VAT number, for its own checks. No rate limit is
documented. Not yet reviewed (REQ-COMP-004): written terms of use for automated queries and whether results may be
stored as evidence; both are part of the open question to DLZ-AGH (OD-05).

## Open points

- OD-05: DLZ-AGH's answer on a full-list export and on terms for automated queries (asked 04.11.2026).
- The interface documentation is version 3.0 from 2020; a new version could change the WSDL without much notice.
