"""Which approved criteria a validation's ``unverified_criteria`` names (#4557).

A Tester records there a criterion it could not verify ("C1", "C1: no device on this host") and also a
tool it could not run that touches no criterion, as its prompt asks for a missing tool. The completion
and milestone gates read this one answer: a criterion an entry names by its ID stays unverified and
blocks; a note naming none is kept on the validation record, shown with it, and blocks nothing when
every criterion passed with evidence.
"""

import re


def named(entries, criterion_ids) -> list[str]:
    """The IDs in ``criterion_ids``, in that order, that any entry names as a whole word."""
    texts = [str(entry) for entry in entries or []]
    return [
        cid
        for cid in criterion_ids
        if any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(cid)}(?![A-Za-z0-9_])", text) for text in texts)
    ]
