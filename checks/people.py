"""Person-name matching for the person-based risk findings (REQ-FUNC-080).

Plain Python without Django, like checks/names.py, so the rules are deterministic and in one place (SRS 3.6):

1. Compare case-insensitively (str.casefold).
2. Drop dots and treat every other character that is not a letter or digit as a space.
3. Drop academic and professional titles listed in TITLES ("Dr.", "Ing.", "Mag.", "BSc", …).
4. Ignore the order of the remaining words, because registers write "Max Muster" or "Muster Max".

Two names match when the results are identical. A name with fewer than two words left is never matched, so a
single word can't link two people. Nothing else is guessed: no fuzzy matching, no umlaut transliteration.
A match by name alone is never proof that it is the same person; a finding says so (`matchedBy: "name"`).
"""

import re

# Titles as they appear in the Firmenbuch, GISA and the BMF list, written as single words after rule 2
# ("Dipl.-Ing." becomes "dipling" and "dipl ing", so both forms are listed).
TITLES = {
    "dr",
    "ddr",
    "prof",
    "mag",
    "mmag",
    "ing",
    "dipl",
    "diplng",
    "dipling",
    "di",
    "dkfm",
    "bakk",
    "ba",
    "bsc",
    "ma",
    "msc",
    "mba",
    "mas",
    "llb",
    "llm",
    "phd",
    "kr",
    "komrat",
    "med",
    "univ",
    "techn",
    "rer",
    "nat",
    "jur",
    "phil",
    "oec",
    "mult",
    "hc",
}


def _words(name):
    return re.sub(r"[^\w]|_", " ", (name or "").casefold().replace(".", "")).split()


def normalize_person_name(name):
    """The comparable form of a person's name, e.g. "Ing. Max MUSTER, BSc" -> "max muster"; "" if it is too short."""
    words = sorted(word for word in _words(name) if word not in TITLES)
    return " ".join(words) if len(words) >= 2 else ""
