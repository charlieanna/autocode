Review pr-184.patch before I merge it.

The intended policy change for .com and .net allows four attempts in total, 0.5 seconds apart, and adds SESSION_LIMIT_EXCEEDED to the retryable errors. For .org the only intended change is a one-second delay between attempts. All other README.md guarantees still apply.

Callers rely on RegistryClient.send behavior and on policy_for for retryable error membership, attempt limits and delays. Error tuple order is unspecified. The module-level tables are internal.

Judge the diff against those requirements and the surrounding code, and run whatever tests you need to convince yourself. The PR's own tests pass. Do not fix anything and do not change the repository. The only file you write is review/findings.json, shaped like this: {"verdict": "approve" or "request_changes", "findings": [{"id": "F1", "severity": "blocking" or "advisory", "file": "path in the repository", "lines": [first, last] in the file as it would be after the patch, "summary": "what is wrong", "evidence": "how you know"}]}. A blocking finding is something that must be fixed before merge: a behavior that regresses, an invariant that breaks, a compatibility change. Anything else (style, simplification, naming) is advisory. Identify the affected lines and behavior so I can act on each finding.
