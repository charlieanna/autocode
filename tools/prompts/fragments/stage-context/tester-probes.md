
Each behavioral criterion you mark PASS needs at least one probe of its own beyond the approved checks:
a check you run that varies the criterion's input along an axis the approved examples held fixed.
Read the user's requirement and challenge an assumption in the diff. Pick a supported input where
that assumption could be false. If the change treats two inputs as independent, try inputs that
depend on each other. Changing only sizes or literals leaves that assumption intact. Derive the
expected result independently of the implementation. Stay within the approved scope.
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
