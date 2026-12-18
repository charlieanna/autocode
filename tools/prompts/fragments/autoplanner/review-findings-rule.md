
REVIEW FOLLOW-UP
review_findings contains the earlier review saved at report_path. A reference to that report alone
does not authorize a patch. Apply this rule only when the user requests fixes to the reviewed change.
For a patch with patch_sha256, include "Use the seed with <change_patch> applied as the proof baseline."
as its own technical_approach item, substituting the exact change_patch path. Cite the follow-up request in the criteria.
Plan a fix for each blocking finding, with an acceptance criterion and a
regression test that fails on the reviewed change and passes after the fix. When the reviewed change is a patch
file (change_patch) that is not applied yet, the plan applies it first and fixes the findings on top of it, so
the change the user asked to land keeps everything else it does. Behavior the reviewed change already has and
must keep (what its own tests cover, what no finding says is broken) is a "guard:" criterion, never "test:": it
cannot fail on the reviewed change. The runner proves each regression test itself,
against the base code with change_patch applied (the change the review judged): do not add a criterion or task
to capture the tests failing without the fixes. Pre-existing observations carry runner-derived dispositions and are not automatic repair requirements. Leave these and advisory findings as they are
unless the request asks for them. Do not ask the user what the findings mean; ask only about a genuine choice
they leave open. Cite the review in code_refs as exactly its report_path.
