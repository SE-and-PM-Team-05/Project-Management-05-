"""Compile locale/*/LC_MESSAGES/django.po into django.mo without GNU gettext (REQ-INT-001).

Django's compilemessages needs GNU gettext's msgfmt, which the team's Windows machines and Render do not have.
The compiled .mo is committed; tests/test_i18n.py fails if it is out of date with its .po.
"""

import ast
import struct

from django.conf import settings
from django.core.management.base import BaseCommand


def parse_po(text):
    """Return {msgid: msgstr} as gettext stores it: plurals joined with NUL, the header under ""."""
    entries, entry, key, fuzzy = {}, {}, None, False

    def flush():
        if "msgid" in entry and not entry.get("fuzzy"):
            msgid = entry["msgid"]
            if "msgid_plural" in entry:
                msgid += "\0" + entry["msgid_plural"]
                msgstr = "\0".join(entry[k] for k in sorted(k for k in entry if k.startswith("msgstr[")))
            else:
                msgstr = entry.get("msgstr", "")
            entries[msgid] = msgstr

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            # A flag comment belongs to the entry that follows it.
            fuzzy = fuzzy or (line.startswith("#,") and "fuzzy" in line)
            continue
        if line.startswith('"'):
            entry[key] += ast.literal_eval(line)
            continue
        key, value = line.split(" ", 1)
        if key == "msgid":
            flush()
            entry, fuzzy = {"fuzzy": fuzzy}, False
        entry[key] = ast.literal_eval(value)
    flush()
    return entries


def mo_bytes(entries):
    """Serialize entries in the GNU .mo format (little-endian, no hash table)."""
    ids = sorted(entries)
    keys = [i.encode() for i in ids]
    values = [entries[i].encode() for i in ids]
    count = len(ids)
    keys_start = 7 * 4 + 16 * count
    values_start = keys_start + sum(len(k) + 1 for k in keys)
    offsets, pos = [], keys_start
    for k in keys:
        offsets += [len(k), pos]
        pos += len(k) + 1
    for v in values:
        offsets += [len(v), pos]
        pos += len(v) + 1
    assert pos >= values_start
    header = struct.pack("<7I", 0x950412DE, 0, count, 7 * 4, 7 * 4 + 8 * count, 0, 0)
    table = struct.pack(f"<{4 * count}I", *offsets)
    return header + table + b"".join(k + b"\0" for k in keys) + b"".join(v + b"\0" for v in values)


class Command(BaseCommand):
    help = "Compile every locale/*/LC_MESSAGES/django.po into django.mo."

    def handle(self, *args, **options):
        for locale_path in settings.LOCALE_PATHS:
            for po in sorted(locale_path.glob("*/LC_MESSAGES/django.po")):
                po.with_suffix(".mo").write_bytes(mo_bytes(parse_po(po.read_text(encoding="utf-8"))))
                self.stdout.write(f"Compiled {po}")
