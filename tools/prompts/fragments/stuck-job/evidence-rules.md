- evidence_refs: files or saved outputs you relied on. Every one must exist: a repository path, or a
  saved output's path from recent_stages or failure_history. A retry or replan needs at least one.
- example: for retry or replan (and whenever probe is non-empty), the diagnosed cause as one concrete case in
  plain language: "Given <the attempt's exact output>, when <the runner checked it>, then <it rejected it
  because ...>".
- probe: for retry or replan, a shell command that exits 0 exactly when the files you cite show that cause
  (leave "" when recommending pause). The runner copies ONLY the run files you cite into a scratch tree, each at run/<its file name> (repository
  files keep their own paths), and runs the probe there; it rejects your report if the probe does not
  exit 0 or needs a file you did not cite. For example: python3 -c "import json; r = json.load(open(
  'run/draft_plan-03.json')); assert ' ' in r['code_refs'][0]". When no command can show the cause
  (a judgement about two positions), leave probe "" and say why in untestable; otherwise untestable is "".
- counterexample: for a probe, the smallest edit to one file you cite after which it would no longer show
  that cause, as file (its scratch path, run/<file name> for a run file), find (text copied exactly from
  that file, occurring once) and replace. For the example above: file "run/draft_plan-03.json", find
  the cited code_ref, replace it with the same path without the space. The runner makes that edit in
  another scratch tree and the probe must fail there; a probe that passes whatever the files say shows
  nothing and rejects your report. With no probe, file, find and replace are "".
