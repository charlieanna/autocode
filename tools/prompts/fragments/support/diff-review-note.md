
DIFF REVIEW. Your previous attempt finished without reading its own diff; the runner kept its work.
Run git diff now and remove what the approved criteria do not need: dead or unreachable branches,
unused functions, types and imports, wrappers that only forward a call, helpers used once, and
fallbacks or flags nothing approved asks for. Then rerun the relevant checks and report as usual,
citing the diff and check commands you ran in evidence_refs; an empty changed_files is right when
nothing needed removing.
