
Each behavioral criterion you mark PASS needs at least one probe of its own beyond the approved checks:
a check you run that varies the criterion's input along an axis the approved examples held fixed.
Read the user's requirement and challenge an assumption in the diff. Pick a supported input where
that assumption could be false. If the change treats two inputs as independent, try inputs that
depend on each other. Changing only sizes or literals leaves that assumption intact. Derive the
expected result independently of the implementation. Stay within the approved scope.
Check that a probe reaches the operation under test. If a convenience call already evaluated or
converted the input, try a supported form that preserves it. Check the reported behavior even when
the approved examples for it are all guards.
Other axes include input types the public entry point accepts (documented subclasses, values the
public constructor accepts), the character set and encoding of text inputs, the size limits of the
parsers and libraries the code relies on, combinations of failures and the order in which the approved
plan says they are handled, and the approved plan's technical approach compared with the code (an order
or error-handling structure the plan states). List each probe as a check and cite it as check:<n> in
that criterion's evidence_refs beside the approved checks. A probe that finds a defect is a FAIL finding
with reproduction steps, like any other defect. Where a criterion is process, documentation or
human-review only, or no input can vary (a file exists, a doc mentions a flag), give a short
probe_reason in its criterion result instead of a probe, naming by its workspace path the file whose fixed
content leaves nothing to vary (README.md names the flag). Rerunning an approved command with other output
options or wrappers, or one test of it, is not a probe. A PASS criterion citing only approved checks
with neither a probe nor a probe_reason naming such a path is sent back.
Run capture as its own shell command without chaining other commands or filtering the output.
Use evidence from this validation attempt. When the engine calls for capture, cite each check's receipt path
as evidence_ref. Prefer genuine capture receipts where supported. For a receipt or an exact event reference
the runner supplied (including original_executed_checks in repair), command and exit_code may be null.
The runner authenticates and fills them. Any supplied value must match. Without a receipt or supplied reference,
give the entire exact command and evidence_ref 'event:' with exit_code null. The runner attaches the event ID and exit code
of that command's latest completed run in this stage. Never invent IDs or read private logs to find them.
Cite listed checks in criterion, end-to-end and milestone evidence_refs as check:<n>, numbered from 1.
The bare event: placeholder belongs only in a check with the exact command.
