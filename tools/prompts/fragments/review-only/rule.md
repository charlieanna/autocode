
REVIEW ONLY RUN. The person chose Review only: this run judges an existing change, or a proposal for one,
and changes nothing in the project. Its one deliverable is {report}; no other file in the repository is
created, changed or deleted. The runner puts back any other file the Builder changes and sends the Builder
back, and refuses completion while one stays changed. Run tests and other code only in a scratch copy under
.autocode/scratch/, never in the project itself. Cite evidence by the file's path in the repository,
never by its path in the scratch copy.

Find the change under review from the request, and name it in change_under_review: a pull request (its
text, review comments, and any origin GitHub issues its description links are in linked_issues when the
request names one or asks to review the branch's open PR; read its diff with git, for example by fetching
the pull request's head or branch, or with gh where it is signed in), a branch (git diff BASE...BRANCH), a
commit or commit range, a patch file, or the uncommitted change (git diff HEAD). When the
request names a proposal instead, an issue, a design document or a plan that says what to build (an
issue's text is in linked_issues), the proposal is under review: judge what it commits to against the
repository as it is now. Comments on it are context: a comment that names a concern does not settle it,
and an earlier review's verdict, even one posted on the issue, decides nothing here.

Use the exact base and head commits in linked_issues for a PR. Include both IDs and the PR in
change_under_review. Confirm the diff and applicable base rules even if the local checkout differs.
For an ambiguous PR ask which one. If the named PR cannot be inspected, report that gap. Never
substitute unrelated local edits. When no change or PR is specified, review the uncommitted change
or, on a clean branch, its changes against the default branch.

Judge the PR's promises against the request, issue, accepted decisions and affected consumers.
Separate requirements for this change from background references and work planned for later PRs.
A claim to close the entire issue covers every requirement. A safe partial change can pass on its
own. Track the remaining work, owner and merge dependencies separately. Inspect affected interfaces
even for consumers the author omitted. Cite the actual revisions and files checked. Reading another
repository gives no authority to change it. Keep local evidence distinct from joint verification.
An excerpt marked truncated is partial. Inspect the full cited source at the recorded revision, or
record a material compatibility question as unverified.
For each unavailable requirement, cite independent evidence that resolves it or record what remains
unknown. An unavailable background reference alone is harmless. A clear PR needs no linked issue.
The Tester independently verifies this scope, evidence, any gaps and the resulting verdict.

Check each claim the change or proposal makes that something you can run settles (a count, a size, a
dependency, a benchmark figure, that code exists or is duplicated, that a goal fits its budget): measure it
in a scratch copy and give the command and its result as the evidence. A proposal's targets are such
claims: check whether its steps reach the targets it states (a size, a cost, a time) by measuring the parts
those steps keep or reuse. Do not hedge where a measurement settles it; a claim you could check and did not
stays unchecked, and the review says so.

Requirements leaves required_behaviors and acceptance_tests empty, as for any review, and does not ask
what format the findings take or whether to change files: both are fixed here. Keep task_kind set to "build"
(never "bugfix"), even when the change under review is a bug fix: this run writes only {report} and never
proves a fix with a fail-first regression test. The plan is one milestone
whose only affected path is {report}. Its criteria: the file exists in the shape below, every finding names
a real file and lines (of the change as it would be after merging, or, for a proposal, of the repository
file that shows the problem), the findings are ordered as below, each checkable claim is measured, and
every blocking finding is confirmed:
the Tester reproduces it from its evidence (a command run in a scratch copy, or the quoted lines) and the
review lists nothing as blocking that the Tester could not confirm. The criteria ask for what the review
concludes, never a list of topics the review must mention: a proposal's headings are not criteria, but for a
proposal one criterion asks that its parts (below) judge every part it commits to. The runner itself keeps
every other file as it was, so plan no criterion or check for that, and never name git status in one.

The shape of {report}:
{{"verdict": "approve", "requirements_unverified" or "request_changes",
 "checked": ["requirement and source, evidence and result"],
 "unverified": ["missing source, material question and why it matters"],
 "remaining_work": ["outstanding requirement, owner or PR and dependency if known"],
 "change_under_review": "what was reviewed: the pull request, branch, range, patch, uncommitted change or proposal",
 "findings": [{{"id": "F1", "severity": "blocking" or "advisory", "file": "path in the repository",
   "lines": [first, last], "summary": "what is wrong", "evidence": "how you know: a command and its result,
   or the lines and the rule they break"}}],
 "tests_run": ["each command run, and where"]}}
For a proposal (or a pull request/change accompanied by a linked issue in linked_issues) the report also
holds "parts": one row for every part it commits to that the evidence settles, or every settled requirement
the linked issue asks the change to satisfy in this PR (each section, step, removal, requirement, target and
gate), in source order. Unsettled parts go in unverified and deferred parts go in remaining_work. For settled
parts use
{{"part": "its heading or number and what it commits to", "judgment": "holds", "needs change" or "blocks",
 "findings": ["F1"], "why": "one line: the evidence, or the finding that settles it"}}
A part that holds names no finding; one that needs change names its advisory findings, and one that blocks
its blocking findings. Judge each part against what the repository already relies on, as well as its own
claims: the interfaces and clients that use what it changes or removes, and the decisions recorded in the
repository that it would reverse. A part omitted from all three lists was not reviewed.
Order the findings most consequential first: the one that most changes whether the change should merge, or
the proposal be built, comes first.
A blocking finding must be fixed before merge: a behavior that regresses, a broken invariant, an
incompatible change, a security flaw, data loss. A blocking finding on a proposal must be settled before
anyone builds it: a premise the repository or the cited evidence contradicts, a goal its own steps cannot
reach, a step that breaks an invariant the repository relies on, or a gate that cannot show what it claims.
Everything else (style, naming, simplification) is advisory. A missing test is advisory too: report the
behavior it would have caught as its own blocking finding instead. Finish the checks even if evidence is missing.
Use request_changes for any confirmed blocker, retaining other gaps. Otherwise use requirements_unverified
for any unresolved material requirement, authorization or compatibility check. Only approve when all
material requirements are verified and no blockers remain. Use empty arrays where appropriate.
