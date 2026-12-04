"""Create a load-test organization with Request Users and one API token each (docs/load-test.md).

    python -m loadtest.seed --users 8 --tokens-file tokens.txt --confirm-not-production

Run it against a test copy of the database (DATABASE_URL), never production: it creates users and tokens. The
throughput test needs at least 7 users, because each user may start 30 checks per minute (REQ-SEC-003) and the test
sends 200. Running it again adds one new token per user and keeps the old ones.
"""

import argparse
import os
import sys
from pathlib import Path

import django

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--users", type=int, default=8)
    parser.add_argument("--tokens-file", required=True, help="where to write the tokens, one per line")
    parser.add_argument("--confirm-not-production", action="store_true", required=True)
    args = parser.parse_args(argv)

    django.setup()
    from django.utils import timezone

    from accounts.models import ApiToken, Organization, User

    organization, _ = Organization.objects.get_or_create(
        name="Load test",
        defaults={
            "address": "Teststraße 1, 3500 Krems",
            "vat_number": "ATU99999999",
            "is_verified": True,
            "terms_accepted_at": timezone.now(),
        },
    )
    values = []
    for number in range(1, args.users + 1):
        user, _ = User.objects.get_or_create(
            email=f"loadtest-{number}@example.invalid",
            defaults={
                "organization": organization,
                "is_request_user": True,
                "first_name": "Load",
                "last_name": str(number),
            },
        )
        _, value = ApiToken.issue(user, f"load test {timezone.now():%Y-%m-%d %H:%M}", created_by=None)
        values.append(value)
    path = Path(args.tokens_file)
    path.write_text("\n".join(values) + "\n", encoding="utf-8")
    path.chmod(0o600)
    print(f"{len(values)} tokens for organization {organization.pk} written to {path}")


if __name__ == "__main__":
    main()
