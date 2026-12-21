"""Person-based risk findings (REQ-FUNC-080, REQ-FUNC-082, SRS UC-11, SCRUM-39).

After the checks have run, the people behind the partner are compared with the people linked to a company on
the BMF list of sham companies:

- The partner's people: the natural persons with a current function in its Firmenbuch extract (managers,
  shareholders, …) and the persons responsible for its GISA licenses. Only taken from a result that names one
  company for sure: the Firmenbuch found exactly one company, GISA was searched by FN. People from an
  AMBIGUOUS_MATCH may belong to another company, so they never reach a finding.
- The people linked to a listed company: the people in the Firmenbuch extract of each listed company with an FN
  (ListedCompanyPerson, synced daily) and the listed persons themselves (sole traders, FakeCompany.is_person).

Names are compared by checks.people.normalize_person_name; a name is all that both sides have in common, so each
finding says `matchedBy: "name"` and a person decides whether it is the same person. The partner's own entry on
the list is left out: that is what listedAsFakeCompany reports.

Findings are separate entries of the response, never a score, and never change allChecksPassed (REQ-FUNC-082):
they are worked out after the summary and stored next to it.
"""

import logging

from .models import FakeCompany, ListedCompanyPerson, SyncLog
from .people import normalize_person_name
from .results import AMBIGUOUS_MATCH, format_utc
from .sources.bmf import normalize_fn

logger = logging.getLogger(__name__)

FINDING = "personLinkedToFakeCompany"
# Where the partner's people come from: check name -> source name in the finding.
PEOPLE_CHECKS = {"inCompanyRegister": "Firmenbuch", "inBusinessLicenseRegister": "GISA"}


def person_findings(partner, checks):
    """The findings for one check request, as response entries (a list, empty when there are none).

    `checks` are the CheckResults of the request. Never raises: a fault here must not cost the stored checks, so
    it is logged and the request gets no findings.
    """
    try:
        return _findings(partner, checks)
    except Exception:
        logger.exception("Person-based risk findings failed")
        return []


def partner_people(checks):
    """[(Person, source)] of the people behind the partner, once each, in the order of the checks."""
    people = []
    for result in checks:
        source = PEOPLE_CHECKS.get(result.check)
        if not source or result.reason == AMBIGUOUS_MATCH or "candidates" in result.details:
            continue
        if result.check == "inBusinessLicenseRegister" and result.details.get("matchedBy") != "companyRegisterNumber":
            continue
        for person in result.people:
            if (person, source) not in people:
                people.append((person, source))
    return people


def own_keys(partner, checks):
    """The partner's own VAT number and FNs, so its own entry on the list never counts as a link."""
    fns = {normalize_fn(partner.company_register_number), normalize_fn(partner.firmenbuch_fn)}
    for result in checks:
        if result.check == "inCompanyRegister":
            fns.add(normalize_fn(result.details.get("companyRegisterNumber", "")))
    return partner.vat_number, fns - {""}


def _is_own(entry, vat_number, fns):
    return (entry.vat_number and entry.vat_number == vat_number) or normalize_fn(entry.company_register_number) in fns


def _listed_company(entry):
    """The listed company as evidence; empty values are left out, as in the BMF check's details."""
    details = {
        "name": entry.name,
        "vatNumber": entry.vat_number,
        "companyRegisterNumber": entry.company_register_number,
        "dateListed": entry.date_listed.isoformat(),
    }
    return {key: value for key, value in details.items() if value}


def _findings(partner, checks):
    people = partner_people(checks)
    by_name = {}
    for person, source in people:
        key = normalize_person_name(person.name)
        if key:
            by_name.setdefault(key, []).append((person, source))
    if not by_name:
        return []
    vat_number, fns = own_keys(partner, checks)
    bmf_sync = SyncLog.last_success(SyncLog.SOURCE_BMF)
    people_sync = SyncLog.last_success(SyncLog.SOURCE_LISTED_PEOPLE)

    links = []  # (normalized name, listed entry, linkedAs, linkSource, data timestamp)
    if people_sync is not None:
        listed_people = list(ListedCompanyPerson.objects.filter(normalized_name__in=by_name))
        listed_fns = {row.company_register_number for row in listed_people}
        if listed_fns:
            entries = {}
            # ponytail: the list has ~1,700 rows, so its FNs are normalized in Python, as in the BMF check.
            for entry in FakeCompany.objects.exclude(company_register_number=""):
                if normalize_fn(entry.company_register_number) in listed_fns:
                    entries.setdefault(normalize_fn(entry.company_register_number), []).append(entry)
            for row in listed_people:
                for entry in entries.get(row.company_register_number, []):
                    links.append((row.normalized_name, entry, row.role, "Firmenbuch", people_sync.end_time))
    if bmf_sync is not None:
        for entry in FakeCompany.objects.filter(is_person=True):
            key = normalize_person_name(entry.name)
            if key in by_name:
                links.append((key, entry, "listedPerson", "BMF", bmf_sync.end_time))

    findings = []
    for key, entry, linked_as, link_source, synced_at in links:
        if _is_own(entry, vat_number, fns):
            continue
        for person, source in by_name[key]:
            finding = {
                "finding": FINDING,
                "person": person.name,
                "role": person.role,
                "roleSource": source,
                "evidence": {
                    "listedCompany": _listed_company(entry),
                    "linkedAs": linked_as,
                    "linkSource": link_source,
                    "matchedBy": "name",
                    "dataTimestamp": format_utc(synced_at),
                },
            }
            if finding not in findings:
                findings.append(finding)
    return findings
