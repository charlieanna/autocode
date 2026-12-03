"""Stopped jobs through the public CLI, with a fast provider and injected deadline.

No private checkpoint is fabricated or edited. Faults are injected at the
provider/stopped-source boundary; source, artifact and TaskRun receipts are the
oracles. A copied Git seed avoids repeated Git setup and no test sleeps.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_run_records as records
from autocode_taskrun import TaskRun, TaskRunError

HERE = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get("AUTOCODE_JOB_TEST_RUNTIME", HERE))
ORIGINAL = "def double(n):\n    return n * 2\n"
DIRTY = "def double(n):\n    return n * 3\n"
BROKEN = "def double(n):\n    return n + 2\n"
LATER = "def double(n):\n    return n - 2\n"

PROVIDER = r"""#!/usr/bin/env python3
import json,os,sys,signal,subprocess,uuid
from pathlib import Path
if sys.argv[1:3]==['sandbox','--help']:
 print('--config -- macos linux');raise SystemExit(0)
if sys.argv[1:2]==['sandbox']:
 raise SystemExit(subprocess.call(sys.argv[sys.argv.index('--')+1:]))
if sys.argv[1:]==['login','status']:
 print('Logged in (offline)');raise SystemExit(0)
if sys.argv[1:]==['--version']:
 print('codex-cli fixture');raise SystemExit(0)
sys.stdin.read()
with Path(os.environ['JOB_CALLS']).open('a') as f:f.write('request\n')
mode=os.environ['JOB_MODE']
# JOB_TIMEOUTS=N: the first N requests time out, later ones succeed (#2605).
if os.environ.get('JOB_TIMEOUTS') and len(Path(os.environ['JOB_CALLS']).read_text().splitlines())>int(os.environ['JOB_TIMEOUTS']):mode='success'
# JOB_APIERRORS=N: the first N requests end on the provider's own APIError row (#3233 rerun).
if os.environ.get('JOB_APIERRORS'):mode='apierror' if len(Path(os.environ['JOB_CALLS']).read_text().splitlines())<=int(os.environ['JOB_APIERRORS']) else 'success'
# JOB_EXITS=N: the first N requests exit without a report, later ones succeed.
if os.environ.get('JOB_EXITS'):mode='exit42' if len(Path(os.environ['JOB_CALLS']).read_text().splitlines())<=int(os.environ['JOB_EXITS']) else 'success'
if mode=='lock':print('Error: database is locked',flush=True);raise SystemExit(42)
if mode=='filtered':print(Path(os.environ['JOB_REPLAY']).read_text(),end='',flush=True);raise SystemExit(0)
print(json.dumps({'type':'thread.started','thread_id':str(uuid.uuid4())}),flush=True)
for i in range(4):print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'fragment '+str(i)}}),flush=True)
if mode in ('success','terminal'):
 result={'design_document':'docs/double.md','summary':'double() adds n to itself','constraints':[],'conflicts':[{'design_says':'double() returns n + n','conflicts_with':'calc.py multiplies by 2','files':['calc.py'],'options':['keep the multiplication','change the design'],'example':'double(3) is computed as 3 * 2','probe':'','counterexample':{'file':'','find':'','replace':''}}]}
 Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(result))
 print(json.dumps({'type':'turn.completed','usage':{'input_tokens':1200,'output_tokens':450}}),flush=True);raise SystemExit(42 if mode=='terminal' else 0)
if mode in ('write','later','missing','corrupt','replace_error','staging_error','mode','cleanup'):
 Path('calc.py').write_text('def double(n):\n    return n + 2\n')
 Path('notes.txt').write_text('changed\n')
 if mode=='mode':Path('calc.py').chmod(0o644)
if mode=='create':Path('scratch.py').write_text('attempt scratch\n')
if mode=='delete':Path('calc.py').unlink();Path('notes.txt').unlink()
if mode=='apierror':
 # The job read source that mentions the denial word; only the provider's error ended it.
 print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'tools/autocode_tool_containment.py: "external_directory": "deny"'}}),flush=True)
 print(json.dumps({'type':'error','error':{'name':'APIError','data':{'message':'Request failed','statusCode':400,'isRetryable':False,'responseBody':json.dumps({'error':{'code':'400','message':'Request failed','param':'Connection prematurely closed BEFORE response'}})}}}),flush=True)
 raise SystemExit(1)
error={'capacity':'resource_exhausted','rate':'429 rate_limit','external':'permission requested: external_directory'}.get(mode,'interrupted partial attempt')
print(json.dumps({'type':'turn.failed','error':{'message':error},'usage':{'input_tokens':1200,'output_tokens':450}}),flush=True)
if mode not in ('exit42','abandon','capacity','rate','external'):os.kill(os.getpid(),signal.SIGTERM)
raise SystemExit(42)
"""

WRAPPER = r"""import json,os,sys
from pathlib import Path
sys.path.insert(0,os.environ['JOB_RUNTIME']+'/tools')
import autocode
import autocode_workflows as workflows
# A new run starts as one whose Requirements named the approved design docs/double.md: the build's
# first stage is then the Design Reviewer's job (check_design). Requirements itself is not modelled.
def named_design(state,*args):
 workflows.from_requirements(state,{'job':'build','intended_outcome':'Build the approved design','design_document':'docs/double.md'})
workflows.begin_requirements=named_design
workflows.begin=named_design
try:import autocode_job_source as source
except ImportError:source=None
mode=os.environ['JOB_MODE']
# Model a provider's saved joint-transport configuration at the normal settings
# boundary, never by editing a checkpoint or replacing the controller.
if os.environ.get('JOB_TRANSPORT'):
 configure=autocode.configure
 def selected_transport(*args,**kwargs):
  selected=configure(*args,**kwargs)
  identity={'fixture':os.environ['JOB_TRANSPORT']}
  if os.environ.get('JOB_TRANSPORT_PATH'):
   identity={'engine':'fixturetool','identity_version':1,'executable':'/fixture/tool',
    'version':'1.0','config_path':os.environ['JOB_TRANSPORT_PATH'],
    'config_sha256':os.environ.get('JOB_TRANSPORT_HASH','a'*64)}
  selected['transport_identities']={'codex':identity}
  return selected
 autocode.configure=selected_transport
import autocode_provider_recovery as provider_recovery
startup=provider_recovery.recover_startup
def no_wait(*args,**kwargs):
 kwargs['sleep']=lambda seconds:None
 return startup(*args,**kwargs)
provider_recovery.recover_startup=no_wait
if mode=='abandon':
 run_role=autocode.run_role
 def crash(**kw):
  try:return run_role(**kw)
  except autocode.support.Paused:os._exit(0)
 autocode.run_role=crash
if mode not in ('success','terminal','abandon','exit42','capacity','rate','external','lock','filtered','apierror'):
 real_deadline=autocode.processes.wait_for_stage
 def deadline(child, seconds, checkpoint, *, activity=None, **kwargs):
  # deadcleanup: the stage's own provider is recorded, then exits: nothing of it is alive at the resume (#4421).
  row=autocode.processes.process_table({child.pid}).get(child.pid) if mode=='deadcleanup' else None
  code=child.wait(timeout=10)
  if os.environ.get('JOB_TIMEOUTS') and len(Path(os.environ['JOB_CALLS']).read_text().splitlines())>int(os.environ['JOB_TIMEOUTS']):
   if os.environ.get('JOB_SLOW_RETRY_START'):
    # Exercise the actual launch monitor with a fake clock before it observes any event.
    # The prior attempt worked until its hard deadline; this retry starts responding after 120 s.
    clock=activity.clock;later=clock()+120;activity.clock=lambda:later
    try:stopped=activity.expired()
    finally:activity.clock=clock
    if stopped:
     checkpoint([]);activity.timeout=stopped;return code,True
   return real_deadline(child, seconds, checkpoint, activity=activity, **kwargs)
  checkpoint([autocode.processes.identity(row)] if row else [])
  if mode in ('cleanup','deadcleanup'):raise autocode.processes.ProcessError('injected cleanup cannot be proved')
  if mode=='idle':
   # Move the real monitor run_role built past its limit: its own reason is the stop reason.
   later=activity.clock()+activity.idle_limit;activity.clock=lambda:later
   activity.timeout=activity.expired();return code,True
  activity.timeout={'kind':'stage','reason':f'Stage exceeded its {seconds}-second hard runtime limit (injected clock)'}
  return code,True
 autocode.processes.wait_for_stage=deadline
if source and mode in ('later','missing','corrupt','replace_error','staging_error','lost_manifest','lost_witness','corrupt_manifest','nocapture'):
 real=source.stopped
 def witness(workspace,base,record):
  real(workspace,base,record)
  if mode=='nocapture':record.pop('job_source',None)
  if mode=='later':(Path(workspace)/'calc.py').write_text('def double(n):\n    return n - 2\n')
  if mode in ('lost_manifest','lost_witness','corrupt_manifest'):
   artifact=Path(record['job_source']['witness' if mode=='lost_witness' else 'capture'])
   if mode=='corrupt_manifest':artifact.write_text('not the original manifest')
   else:artifact.unlink()
  if mode in ('missing','corrupt'):
   capture=json.loads(Path(record['job_source']['capture']).read_text())
   blob=Path(capture['blobs']['notes.txt'])
   if mode=='missing':blob.unlink()
   else:blob.write_text('not the original bytes')
 source.stopped=witness
 if mode=='replace_error':
  replace=source.os.replace
  def fail(a,b,**kwargs):
   if Path(b).name=='notes.txt':raise OSError('injected replacement failure')
   return replace(a,b,**kwargs)
  source.os.replace=fail
 if mode=='staging_error':
  create=source.tempfile.mkstemp
  def fail(*a,**kw):
   if kw.get('prefix')=='.autocode-restore-':raise OSError('injected staging failure')
   return create(*a,**kw)
  source.tempfile.mkstemp=fail
raise SystemExit(autocode.main())
"""


class JobHarness(unittest.TestCase):
    """The copied seed, fake provider and wrapper; no tests of its own (tests/test_job_route.py borrows it)."""

    @classmethod
    def setUpClass(cls):
        cls.seed_temp = tempfile.TemporaryDirectory(prefix="job-failure-seed-")
        cls.seed = Path(cls.seed_temp.name) / "seed"
        cls.seed.mkdir()
        (cls.seed / ".gitignore").write_text(".autocode/\n__pycache__/\n")
        (cls.seed / "calc.py").write_text(ORIGINAL)
        (cls.seed / "docs").mkdir()
        (cls.seed / "docs" / "double.md").write_text("# Double\n\ndouble(n) returns n + n.\n")
        subprocess.run(["git", "init", "-q", str(cls.seed)], check=True)
        # A copied seed must stay immutable while each case copies its objects.
        subprocess.run(["git", "-C", str(cls.seed), "config", "maintenance.auto", "false"], check=True)
        subprocess.run(["git", "-C", str(cls.seed), "config", "gc.auto", "0"], check=True)
        subprocess.run(["git", "-C", str(cls.seed), "add", "-A"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(cls.seed),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "-qm",
                "seed",
            ],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.seed_temp.cleanup()

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="job-failure-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.workspace = root / "project"
        shutil.copytree(self.seed, self.workspace)
        (self.workspace / "notes.txt").write_text("memo\n")
        private = self.workspace / ".autocode"
        bindir = private / "bin"
        bindir.mkdir(parents=True)
        (bindir / "codex").write_text(PROVIDER)
        (bindir / "codex").chmod(0o755)
        self.wrapper = private / "wrapper.py"
        self.wrapper.write_text(WRAPPER)
        self.calls = private / "calls"
        self.env = {
            "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
            "AUTOCODE_HOME": str(root / "registry"),
            # An empty config home, so the CLI never reads the developer's default_provider (#1933).
            "XDG_CONFIG_HOME": str(root / "config"),
            "AUTOCODE_PROVIDER": "",
            "PYTHONDONTWRITEBYTECODE": "1",
            "JOB_RUNTIME": str(RUNTIME),
            "JOB_CALLS": str(self.calls),
        }
        self.options = (
            "--engine",
            "codex",
            "--tester-model",
            "gpt-6-sol",
            "--task-planner-model",
            "gpt-6-sol",
            "--max-stage-seconds",
            "900",
            # No room under the run's total time to extend a stopped job's deadline (#2605), so a
            # timed-out job still pauses for the exact retry these cases exercise.
            "--max-seconds",
            "900",
            "--max-idle-seconds",
            "0",
            "--max-tool-seconds",
            "0",
        )

    def start(self, mode="timeout"):
        self.env["JOB_MODE"] = mode
        return TaskRun.start(
            self.workspace,
            "Implement the approved design docs/double.md as written.",
            command=(sys.executable, "-B", str(self.wrapper)),
            options=self.options,
            env=self.env,
            timeout=60,
        )

    def count(self):
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def finished(self, view):
        """The Design Reviewer's report was accepted: its conflict stops the run before any planning."""
        self.assertEqual("PAUSED_DESIGN_CONFLICT", view["status"], view)
        self.assertTrue((self.workspace / "docs/double.blockers.json").is_file())

    def ended(self, run, cause, calls):
        """AutoCode ended the run with a recorded outcome: nothing for a person to answer or retry."""
        view = run.status()
        self.assertEqual("PAUSED_INTERVENTION", view["status"], view)
        self.assertFalse(view["done"])
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        outcome = view["recovery"]["outcome"]
        self.assertEqual(("could_not_finish", cause), (outcome["result"], outcome["evidence"]["cause"]))
        self.assertEqual(calls, self.count())
        return outcome

    def paused(self, run, stage="check_design", *, blocked=False):
        view = run.status()
        self.assertEqual("PAUSED_JOB_FAILURE", view["status"], view)
        self.assertEqual(stage, view["next_stage"])
        self.assertFalse(view["done"])
        self.assertEqual("recover_source" if blocked else "retry_job", view["needs"]["kind"], view["needs"])
        if blocked:
            self.assertIsNone(view["next_command"])
        self.assertFalse(view["needs"].get("questions"))
        self.assertTrue(view["needs"]["job_retry_token"])
        self.assertEqual(1, self.count())
        return view["needs"]


class JobDeadlineExtensionTests(JobHarness):
    """#2605: a job's hard stage deadline is AutoCode's to settle, on the same model, inside the run's caps."""

    def roomy(self, timeouts=None):
        options = list(self.options)
        options[options.index("--max-seconds") + 1] = "5000"
        self.options = tuple(options)
        if timeouts is not None:
            self.env["JOB_TIMEOUTS"] = str(timeouts)

    def limits(self, run):
        """The run's saved limits, from the status document's settings."""
        shown = subprocess.run(
            [*run.command, "--run-dir", str(run.run_dir), "--status", "--json"],
            env=run.env,
            cwd=run.cwd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, shown.returncode, shown.stderr)
        return json.loads(shown.stdout)["settings"]["limits"]

    def test_a_timed_out_job_retries_on_a_longer_deadline_and_completes_without_a_question(self):
        self.roomy(timeouts=1)
        run = self.start()
        view = run.status()
        self.finished(view)
        self.assertEqual(2, self.count())
        # #2823: the longer deadline was the retry's own; the run keeps the limit the person set.
        self.assertEqual(900, self.limits(run)["stage_timeout_seconds"])
        self.assertEqual(5000, self.limits(run)["max_seconds"])

    def test_extensions_stop_at_two_and_the_job_then_pauses_for_its_exact_retry(self):
        self.roomy()
        run = self.start()
        view = run.status()
        self.assertEqual("PAUSED_JOB_FAILURE", view["status"], view)
        self.assertEqual(3, self.count())
        # Each retry ran on its own doubled deadline (900, 1800, 3600); the run's limit is unchanged (#2823).
        self.assertIn("3600-second", view["needs"]["reason"])
        self.assertEqual(900, self.limits(run)["stage_timeout_seconds"])
        self.assertTrue(view["needs"]["job_retry_token"])
        # The exact retry keeps the last deadline the job ran on, not the run's shorter one.
        again = run.retry_job(view["needs"]["job_retry_token"])
        self.assertEqual("PAUSED_JOB_FAILURE", again["status"], again)
        self.assertEqual(4, self.count())
        self.assertIn("3600-second", again["needs"]["reason"])
        self.assertEqual(900, self.limits(run)["stage_timeout_seconds"])

    def test_a_longer_job_retry_survives_a_slow_initial_stream_without_a_model_question(self):
        self.roomy(timeouts=1)
        options = list(self.options)
        at = options.index("--max-idle-seconds")
        del options[at : at + 2]  # the runner's default, as in the live acceptance-test job
        self.options = tuple(options)
        self.env["JOB_SLOW_RETRY_START"] = "1"
        run = self.start()
        view = run.status()
        self.assertEqual("PAUSED_DESIGN_CONFLICT", view["status"], view.get("needs"))
        self.assertTrue((self.workspace / "docs/double.blockers.json").is_file())
        self.assertEqual(2, self.count())
        self.assertEqual(900, self.limits(run)["stage_timeout_seconds"])
        self.assertEqual(300, self.limits(run)["idle_timeout_seconds"])

    def test_no_extension_without_room_under_the_total_time_cap(self):
        run = self.start()
        self.paused(run)
        self.assertEqual(900, self.limits(run)["stage_timeout_seconds"])


class JobProviderErrorRetryTests(JobHarness):
    """#3233 rerun: a job its provider stopped with an API error retries once, without a question."""

    def test_a_provider_error_retries_once_and_completes_without_a_question(self):
        self.env["JOB_APIERRORS"] = "1"
        run = self.start("success")
        self.finished(run.status())
        self.assertEqual(2, self.count())

    def test_a_second_provider_error_ends_the_run_with_its_evidence(self):
        # Before: the run paused for a person to press "retry" a second time.
        self.env["JOB_APIERRORS"] = "9"
        run = self.start("success")
        outcome = self.ended(run, "retries_spent", 2)
        reason = outcome["reason"]
        self.assertIn("the provider returned an error", reason)
        self.assertIn("400 Request failed: Connection prematurely closed BEFORE response", reason)
        self.assertIn("already retried", reason)
        self.assertNotIn("external-directory", reason)
        (retry,) = outcome["evidence"]["automatic_retries"]
        self.assertEqual("provider_error", retry["cause"])
        run.advance()
        self.assertEqual(2, self.count(), "an ended run launches nothing")

    def test_a_job_that_exits_without_a_report_retries_once_and_completes(self):
        self.env["JOB_EXITS"] = "1"
        run = self.start("success")
        self.finished(run.status())
        self.assertEqual(2, self.count())


class JobFailureTaskRunTests(JobHarness):
    def test_t1_timed_out_design_check_pauses_under_its_owner(self):
        run = self.start()
        need = self.paused(run)
        self.assertEqual("build", run.status()["workflow"])
        self.assertIn("900-second", need["reason"])
        self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())
        usage = run.status()["usage"]["tokens"]
        self.assertEqual(1200, usage["input_tokens"])
        self.assertEqual(450, usage["output_tokens"])
        logs = list(Path(need["archive"]).glob("*.jsonl"))
        self.assertEqual(1, len(logs))
        events = [json.loads(line) for line in logs[0].read_text().splitlines()]
        self.assertEqual(4, len([e for e in events if e.get("type") == "item.completed"]))
        finished = [
            json.loads(line)
            for line in (run.run_dir / "activity.jsonl").read_text().splitlines()
            if json.loads(line).get("event") == "stage_finished" and json.loads(line).get("stage") == "check_design"
        ]
        self.assertEqual(1, len(finished))
        self.assertTrue(finished[0]["timed_out"])
        self.assertEqual(-15, finished[0]["exit_code"])
        self.assertEqual(0, finished[0]["changed_files"])

    def test_idle_stop_of_a_job_names_its_limit_and_the_retry_that_keeps_it(self):
        # #298 review: the generic advice (--resume-paused --max-idle-seconds N) saves a new limit, and
        # a changed limit makes this job's exact retry stale, so a job's idle stop must not offer it.
        options = list(self.options)
        options[options.index("--max-idle-seconds") + 1] = "240"
        self.options = tuple(options)
        run = self.start("idle")
        need = self.paused(run)
        self.assertIn(
            "Design Reviewer: No new provider activity within the inactivity limit (240 seconds, set explicitly; "
            "an exact job retry runs under the same limit; a different limit needs a new run)",
            need["reason"],
        )
        self.assertNotIn("--max-idle-seconds", need["reason"])
        run.env["JOB_MODE"] = "success"
        view = run.retry_job(need["job_retry_token"])
        self.finished(view)
        self.assertEqual(2, self.count())

    def test_t2_abandon_names_the_owning_reviewer_and_retains_fragments(self):
        run = self.start("abandon")
        proc = subprocess.run(
            [*run.command, "--status", "--workspace", str(self.workspace), "--run-dir", str(run.run_dir)],
            env={**os.environ, **run.env},
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        selected = json.loads(proc.stdout)["attempt_id"]
        self.assertEqual(1, self.count())
        action = subprocess.run(
            [
                *run.command,
                "--abandon-stage",
                selected,
                "--workspace",
                str(self.workspace),
                "--run-dir",
                str(run.run_dir),
            ],
            env={**os.environ, **run.env},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, action.returncode, action.stderr)
        view = run.status()
        self.assertEqual("PAUSED_STAGE_ABANDONED", view["status"], view)
        self.assertEqual("check_design", view["next_stage"])
        self.assertIn("Reviewer", view["stop_reason"])
        self.assertIn("explicit fresh retry", view["stop_reason"])
        self.assertEqual(1, self.count())
        self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())
        logs = list(Path(view["needs"]["archive"]).glob("*.jsonl"))
        self.assertTrue(logs)
        self.assertEqual(4, logs[0].read_text().count("fragment "))

    def test_terminal_turn_is_retained_for_reconciliation(self):
        run = self.start("terminal")
        view = run.status()
        self.assertNotEqual("PAUSED_JOB_FAILURE", view["status"], view)
        self.assertEqual(1, self.count())
        self.assertFalse(list(run.run_dir.rglob("archived-design-check-*")))
        self.assertTrue(list(run.run_dir.rglob("design-check-01.jsonl")))

    def test_t3_explicit_retry_launches_exactly_one_fresh_attempt(self):
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        run.env["JOB_MODE"] = "success"
        view = run.retry_job(token)
        self.finished(view)
        self.assertEqual(2, self.count())
        with self.assertRaises(TaskRunError):
            run.retry_job(token)
        self.assertEqual(2, self.count())

    def test_a_finished_attempt_left_without_a_record_does_not_block_the_retry(self):
        # #4442: an attempt whose provider stopped left its artifacts but no stage record; the next launch took its
        # number and paused PAUSED_UNCERTAIN_STAGE with no action that could settle it.
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        [archived] = [p for p in (run.run_dir / "iterations").rglob("archived-*") if p.is_dir()]
        orphan = archived.parent / archived.name.removeprefix("archived-").rsplit("-", 1)[0].replace("-01", "-02")
        orphan.with_name(orphan.name + ".prompt.md").write_text("an earlier attempt's prompt\n")
        orphan.with_name(orphan.name + ".jsonl").write_text(json.dumps({"type": "thread.started"}) + "\n")
        run.env["JOB_MODE"] = "success"
        self.finished(run.retry_job(token))
        self.assertEqual(2, self.count())
        state = json.loads((run.run_dir / "state.json").read_text())
        [settled] = [r for r in state["stages"] if r.get("orphaned_attempt")]
        self.assertTrue(settled["interrupted"])
        self.assertFalse(orphan.with_name(orphan.name + ".jsonl").exists())

    def test_t4_retry_rejects_stale_source_revision(self):
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        (self.workspace / "calc.py").write_text(BROKEN)
        with self.assertRaisesRegex(TaskRunError, "Source changed"):
            run.retry_job(token)
        self.assertEqual(1, self.count())
        self.assertEqual(BROKEN, (self.workspace / "calc.py").read_text())

    def test_t6_provider_stops_retry_once_then_end_and_a_denial_ends_at_once(self):
        # Before: each paused for a person to press "retry", a decision with nothing to decide.
        for mode, reason, cause, calls in (
            ("capacity", "capacity", "retries_spent", 2),
            ("rate", "rate limit", "retries_spent", 2),
            ("external", "external-directory", "external_directory", 1),
            ("lock", "database is locked", "retries_spent", 2),
        ):
            with self.subTest(mode=mode):
                run = self.start(mode)
                outcome = self.ended(run, cause, calls)
                self.assertIn(reason, outcome["reason"])
                run.advance()
                self.assertEqual(calls, self.count())
                self.calls.unlink()

    def test_a_content_filter_finish_at_a_clean_exit_names_the_refusal(self):
        self.options = (*self.options, "--no-auto-select")
        self.env["JOB_REPLAY"] = str(HERE / "tools" / "fixtures" / "opencode-content-filter-finish-run.jsonl")
        need = self.paused(self.start("filtered"))
        # The refusal is named first; #520 then adds the route-architect answer that continues on another model.
        self.assertTrue(
            need["reason"].startswith(
                "Design Reviewer: the provider's content filter refused the response on gpt-6-sol"
            ),
            need["reason"],
        )
        self.assertIn("--answer route-architect=MODEL", need["reason"])

    def test_a_compacted_context_at_a_clean_exit_names_the_stop_and_refuses_the_report(self):
        """The Kilo overflow log (#1942): the provider compacted and wrote a report, then exited 0."""
        self.options = (*self.options, "--no-auto-select")
        self.env["JOB_REPLAY"] = str(HERE / "tools" / "fixtures" / "kilo-context-overflow-run.jsonl")
        need = self.paused(self.start("filtered"))
        self.assertTrue(
            need["reason"].startswith(
                "Design Reviewer: the request exceeded the model's context window on gpt-6-sol (ContextOverflowError"
            ),
            need["reason"],
        )
        self.assertIn("a request held 2422 tokens after the previous one held 533595", need["reason"])
        self.assertIn("--answer route-architect=MODEL", need["reason"])
        self.assertFalse((self.workspace / "docs/double.blockers.json").exists())

    def test_t7_successful_read_only_check_is_applied(self):
        run = self.start("success")
        view = run.status()
        self.finished(view)
        self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())
        self.assertEqual(1, self.count())
        blockers = json.loads((self.workspace / "docs/double.blockers.json").read_text())
        self.assertEqual(["calc.py"], blockers["conflicts"][0]["files"])

    def test_ac14_plain_resume_keeps_pause_and_spends_nothing(self):
        run = self.start()
        self.paused(run)
        run.resume_paused()
        self.paused(run)

    def test_ac15_retry_rejects_model_effort_and_limit_changes(self):
        # Make "high" a real change rather than depending on an earlier rejected
        # model flag having silently mutated the checkpoint.
        self.options = (*self.options, "--tester-reasoning-effort", "medium")
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        held = run.status()
        for flags in (
            ("--tester-model", "gpt-6-astra"),
            ("--tester-reasoning-effort", "high"),
            ("--max-stage-seconds", "901"),
        ):
            with self.subTest(flags=flags):
                changed = TaskRun(
                    self.workspace, run.run_dir, command=run.command, options=flags, env=run.env, timeout=60
                )
                with self.assertRaisesRegex(TaskRunError, "configuration|limits"):
                    changed.retry_job(token)
                self.assertEqual(1, self.count())
                after = run.status()
                for field in ("needs", "routes", "usage"):
                    self.assertEqual(held[field], after[field], field)

    def test_saved_joint_transport_change_invalidates_retry(self):
        self.env["JOB_TRANSPORT"] = "original"
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        run.env.update(JOB_TRANSPORT="changed", JOB_MODE="success")
        with self.assertRaisesRegex(TaskRunError, "configuration|limits"):
            run.retry_job(token)
        self.assertEqual(1, self.count())

    def test_byte_identical_relocated_transport_retries_once_through_cli(self):
        self.env.update(JOB_TRANSPORT="configured", JOB_TRANSPORT_PATH="/old/install/provider.toml")
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        run.env.update(JOB_TRANSPORT_PATH="/new/install/provider.toml", JOB_MODE="success")
        after = run.retry_job(token)
        self.finished(after)
        self.assertEqual(2, self.count())
        self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())

    def test_relocated_transport_with_different_bytes_still_rejects_retry(self):
        self.env.update(JOB_TRANSPORT="configured", JOB_TRANSPORT_PATH="/old/install/provider.toml")
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        run.env.update(JOB_TRANSPORT_PATH="/new/install/provider.toml", JOB_TRANSPORT_HASH="b" * 64)
        with self.assertRaisesRegex(TaskRunError, "configuration|limits"):
            run.retry_job(token)
        self.assertEqual(1, self.count())

    def test_non_executable_mode_change_invalidates_retry(self):
        run = self.start()
        token = self.paused(run)["job_retry_token"]
        (self.workspace / "calc.py").chmod(0o600)
        with self.assertRaisesRegex(TaskRunError, "Source changed"):
            run.retry_job(token)
        self.assertEqual(1, self.count())

    def test_ac18_old_token_cannot_authorize_a_new_failure(self):
        run = self.start()
        old = self.paused(run)["job_retry_token"]
        run.retry_job(old)
        latest = run.status()["needs"]["job_retry_token"]
        self.assertNotEqual(old, latest)
        self.assertEqual(2, self.count())
        with self.assertRaisesRegex(TaskRunError, "token"):
            run.retry_job(old)
        self.assertEqual(2, self.count())

    def test_ac19_ordinary_failure_is_archived_once_on_repeated_attach(self):
        run = self.start("exit42")
        outcome = self.ended(run, "retries_spent", 2)
        for _ in range(2):
            again = TaskRun(
                self.workspace, run.run_dir, command=run.command, options=run.options, env=run.env, timeout=60
            )
            again.advance()
            self.ended(again, "retries_spent", 2)
        archive = Path(outcome["evidence"]["archive"]).parent
        for attempt in ("01", "02"):
            self.assertEqual(1, len(list(archive.glob(f"archived-design-check-{attempt}-*"))), attempt)

    def test_ac29_crash_before_capture_with_unchanged_source_keeps_exact_retry(self):
        run = self.start("nocapture")
        need = self.paused(run)
        self.assertEqual([], need["unrestored"])
        run.retry_job(need["job_retry_token"])
        self.assertEqual(2, self.count())

    def test_ac30_crash_before_capture_retry_refuses_a_later_workspace_edit(self):
        run = self.start("nocapture")
        need = self.paused(run)
        (self.workspace / "calc.py").write_text(LATER)
        with self.assertRaisesRegex(TaskRunError, "Source changed"):
            run.retry_job(need["job_retry_token"])
        self.assertEqual(1, self.count())

    def test_ac20_created_file_is_deleted(self):
        run = self.start("create")
        need = self.paused(run)
        self.assertFalse((self.workspace / "scratch.py").exists())
        self.assertIn("scratch.py", need["write_diagnosis"]["deleted"])

    def test_ac21_dirty_tracked_and_untracked_originals_are_restored(self):
        (self.workspace / "calc.py").write_text(DIRTY)
        run = self.start("write")
        need = self.paused(run)
        self.assertEqual(DIRTY, (self.workspace / "calc.py").read_text())
        self.assertEqual("memo\n", (self.workspace / "notes.txt").read_text())
        self.assertEqual(["calc.py", "notes.txt"], need["write_diagnosis"]["restored"])

    def test_ac22_later_user_edit_is_preserved_and_blocks_retry(self):
        run = self.start("later")
        need = self.paused(run, blocked=True)
        self.assertEqual(LATER, (self.workspace / "calc.py").read_text())
        self.assertIn("calc.py", need["unrestored"])
        with self.assertRaisesRegex(TaskRunError, "Unrestored"):
            run.retry_job(need["job_retry_token"])
        self.assertEqual(1, self.count())

    def test_ac24_exact_executable_mode_is_restored(self):
        (self.workspace / "calc.py").chmod(0o755)
        run = self.start("mode")
        self.paused(run)
        self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())
        self.assertEqual(0o755, stat.S_IMODE((self.workspace / "calc.py").stat().st_mode))

    def test_ac25_missing_and_corrupt_original_capture_block_retry(self):
        for mode in ("missing", "corrupt"):
            with self.subTest(mode=mode):
                run = self.start(mode)
                need = self.paused(run, blocked=True)
                self.assertEqual("changed\n", (self.workspace / "notes.txt").read_text())
                self.assertIn("notes.txt", need["unrestored"])
                with self.assertRaisesRegex(TaskRunError, "Unrestored"):
                    run.retry_job(need["job_retry_token"])
                self.assertEqual(1, self.count())
                self.calls.unlink()
                (self.workspace / "notes.txt").write_text("memo\n")

    def test_unchanged_source_retries_when_capture_artifact_is_unavailable(self):
        for mode in ("lost_manifest", "lost_witness", "corrupt_manifest"):
            with self.subTest(mode=mode):
                self.calls.unlink(missing_ok=True)
                run = self.start(mode)
                need = self.paused(run)
                self.assertEqual([], need["unrestored"])
                self.assertTrue(need["write_diagnosis"]["original_identity_verified"])
                archive = Path(need["archive"])
                self.assertTrue(list(archive.glob("*.jsonl")))
                run.env["JOB_MODE"] = "success"
                view = run.retry_job(need["job_retry_token"])
                self.finished(view)
                self.assertEqual(2, self.count())
                self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())
                self.assertEqual("memo\n", (self.workspace / "notes.txt").read_text())
                self.calls.unlink()

    def test_exact_manual_restoration_unblocks_a_retained_failure(self):
        run = self.start("missing")
        need = self.paused(run, blocked=True)
        self.assertEqual(["notes.txt"], need["unrestored"])
        self.assertEqual("changed\n", (self.workspace / "notes.txt").read_text())
        with self.assertRaisesRegex(TaskRunError, "Unrestored"):
            run.retry_job(need["job_retry_token"])
        (self.workspace / "notes.txt").write_text("memo\n")
        run.env["JOB_MODE"] = "success"
        view = run.retry_job(need["job_retry_token"])
        self.finished(view)
        self.assertEqual(2, self.count())
        self.assertTrue(list(Path(need["archive"]).glob("*.jsonl")))

    def test_missing_manifest_does_not_waive_mode_source_token_or_config_checks(self):
        run = self.start("lost_manifest")
        need = self.paused(run)
        run.env["JOB_MODE"] = "success"
        original_mode = stat.S_IMODE((self.workspace / "calc.py").stat().st_mode)
        for contents, mode in ((BROKEN, original_mode), (ORIGINAL, 0o600)):
            (self.workspace / "calc.py").write_text(contents)
            (self.workspace / "calc.py").chmod(mode)
            with self.assertRaisesRegex(TaskRunError, "Source changed"):
                run.retry_job(need["job_retry_token"])
            self.assertEqual(1, self.count())
            self.assertEqual(contents, (self.workspace / "calc.py").read_text())
        (self.workspace / "calc.py").chmod(original_mode)
        with self.assertRaisesRegex(TaskRunError, "token"):
            run.retry_job("jr:wrong")
        changed = TaskRun(
            self.workspace,
            run.run_dir,
            command=run.command,
            options=("--max-stage-seconds", "901"),
            env=run.env,
            timeout=60,
        )
        with self.assertRaisesRegex(TaskRunError, "configuration|limits"):
            changed.retry_job(need["job_retry_token"])
        self.assertEqual(1, self.count())
        # The changed-settings rejection is not a successful retry or a budget grant.

    def test_ac27_deleted_dirty_tracked_and_untracked_originals_return(self):
        (self.workspace / "calc.py").write_text(DIRTY)
        (self.workspace / "notes.txt").chmod(0o600)
        run = self.start("delete")
        self.paused(run)
        self.assertEqual(DIRTY, (self.workspace / "calc.py").read_text())
        self.assertEqual("memo\n", (self.workspace / "notes.txt").read_text())
        self.assertEqual(0o600, stat.S_IMODE((self.workspace / "notes.txt").stat().st_mode))

    def test_ac28_staging_and_replace_errors_keep_current_bytes_and_clean_temps(self):
        for mode in ("staging_error", "replace_error"):
            with self.subTest(mode=mode):
                run = self.start(mode)
                need = self.paused(run, blocked=True)
                self.assertEqual("changed\n", (self.workspace / "notes.txt").read_text())
                self.assertIn("notes.txt", need["unrestored"])
                self.assertFalse(list(self.workspace.glob(".autocode-restore-*")))
                self.assertTrue(list(run.run_dir.rglob("*.source/*")))
                with self.assertRaisesRegex(TaskRunError, "Unrestored"):
                    run.retry_job(need["job_retry_token"])
                self.assertEqual(1, self.count())
                self.calls.unlink()
                (self.workspace / "notes.txt").write_text("memo\n")

    def test_unproven_process_cleanup_retains_attempt_without_restoration(self):
        run = self.start("cleanup")
        view = run.status()
        self.assertNotEqual("PAUSED_JOB_FAILURE", view["status"], view)
        self.assertEqual("check_design", view["next_stage"])
        self.assertEqual(1, self.count())
        self.assertEqual(BROKEN, (self.workspace / "calc.py").read_text())
        self.assertFalse(list(run.run_dir.rglob("*.witness.json")))
        self.assertFalse(list(run.run_dir.rglob("archived-design-check-*")))

    def test_resuming_a_process_cleanup_pause_retries_the_job_instead_of_crashing(self):
        # #4421: the resume after PAUSED_PROCESS_CLEANUP authorized the job's automatic retry,
        # which leaves no stop_reason, and the controller then crashed on KeyError 'stop_reason'.
        options = list(self.options)
        options[options.index("--max-seconds") + 1] = "5000"
        self.options = tuple(options)
        run = self.start("deadcleanup")
        self.assertEqual("PAUSED_PROCESS_CLEANUP", run.status()["status"])
        self.env["JOB_MODE"] = "success"
        view = run.resume_paused()
        self.assertNotEqual("PAUSED_CONTROLLER_EXIT", view["status"], view)
        self.finished(view)
        self.assertEqual(2, self.count())
        self.assertEqual(ORIGINAL, (self.workspace / "calc.py").read_text())

    def test_generic_retry_boolean_does_not_authorize_a_job(self):
        run = self.start()
        self.paused(run)
        with self.assertRaisesRegex(TaskRunError, "token"):
            run.retry_failed_stage()
        self.assertEqual(1, self.count())


class JobRecoveryRouteTests(unittest.TestCase):
    def test_t8_build_and_planning_routes_are_preserved(self):
        for stage, role, expected in (
            ("tester", "tester", ("review_completion", "EXECUTING")),
            ("builder", "builder", ("review_completion", "EXECUTING")),
            ("review_completion", "task_planner", ("review_completion", "EXECUTING")),
            ("draft_plan", "task_planner", ("draft_plan", "DISCOVERING")),
        ):
            with self.subTest(stage=stage):
                self.assertEqual(expected, records.timeout_recovery_route({}, {"stage": stage, "role": role}))

    def test_a_person_stop_keeps_the_stopped_stage(self):
        for stage, role in (("builder", "builder"), ("tester", "tester"), ("review_completion", "task_planner")):
            with self.subTest(stage=stage):
                record = {"stage": stage, "role": role, "timeout_kind": "person"}
                self.assertEqual((stage, "EXECUTING"), records.timeout_recovery_route({}, record))

    def test_every_job_keeps_its_stage(self):
        for stage in ("check_design", "investigate_stuck", "collect_design", "write_acceptance_tests"):
            with self.subTest(stage=stage):
                self.assertEqual(
                    (stage, "PAUSED_OR_BLOCKED"), records.timeout_recovery_route({}, {"stage": stage, "role": "tester"})
                )

    def test_cross_tool_reroute_matches_job_retry_configuration(self):
        # #4491: when quota_route.assign switches a stopped workflow job across tools (codex -> agy),
        # route_configuration_matches accepts the updated provider + transport_identities so reroute()
        # issues a valid retry token instead of leaving the job paused at PAUSED_JOB_FAILURE.
        import autocode_job_failure as jf
        import autocode_quota_route as qr

        codex_id = {"engine": "codex", "identity_version": 1, "executable": "/usr/bin/codex", "config_sha256": "a" * 64}
        agy_id = {"engine": "agy", "identity_version": 1, "executable": "/usr/bin/agy", "config_sha256": "b" * 64}
        state = {
            "status": "PAUSED_JOB_FAILURE",
            "settings": {
                "engine": "opencode",
                "provider": "claude",
                "roles": {
                    "builder": {"engine": "opencode", "provider": "claude", "model": "claude-sonnet-5-5"},
                    "acceptance_tester": {"engine": "opencode", "provider": "codex", "model": "gpt-6.2-sol"},
                },
                "transport_identities": {"role:acceptance_tester": {"provider": "codex", "identity": codex_id}},
            },
            "user_events": [],
        }
        failure = {"attempt_id": "001/acc-01", "configuration": jf.configuration(state)}
        assignment = qr.assign(
            state,
            "acceptance_tester",
            "gemini-4-neon",
            at="2026-12-03T15:06:01Z",
            via="runner",
            attempt={"stage": "write_acceptance_tests", "attempt_id": "001/acc-01", "pause_status": qr.QUOTA_STATUS},
            actor="runner",
            tool={"provider": "agy", "identity": agy_id},
        )
        self.assertTrue(jf.retry_admission.route_configuration_matches(state, failure, assignment))


if __name__ == "__main__":
    unittest.main()
