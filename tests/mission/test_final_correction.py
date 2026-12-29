"""Final correction regressions: HOR-041..HOR-043.

Each counterexample is exercised through the public path (CLI or the runner
used by it) with a persistent SQLite database. No pilot script may inject an
inspection policy by hand: the policy must come from the persisted plan.
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hor.mission.directive import (HermesCompilation, original_requirements,  # noqa: E402
                                   validate_hermes_compilation)
from hor.mission.runner import MissionRunner, RunnerResult  # noqa: E402
from hor.mission.states import MissionState  # noqa: E402
from hor.mission.store import MissionStore, RunFacts  # noqa: E402

DIRECTIVE = "1. Tulis A.txt berisi: A:alpha\n2. Tulis B.txt dari A.txt berisi: B:beta\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="wp10_"))
        self.db = self.ws / "m.db"
        self.store = MissionStore(self.db)
        self.mid = self.store.create_mission("m", str(self.ws))

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass

    def runner(self):
        return MissionRunner(self.store, None, str(self.ws), None, "hrt/x",
                             acceptance="deterministic", evidence_dir=str(self.ws / "evidence"))

    def dispatched_run(self, tid="A", content="A:alpha"):
        self.store.mission_to(self.mid, MissionState.RUNNING, "r", "tes")
        self.store.add_task(self.mid, tid, tid, f"Tulis {tid}.txt berisi {content}",
                            expected_content=content)
        r = self.runner()
        r.register_artifact(tid, str(self.ws / f"{tid}.txt"), expected_content=content)
        c = self.store.claim(tid, owner_pid=1, owner_created_epoch_ms=1)
        r._persist_manifest(c)
        self.store.mark_dispatch_attempted(c.run_id, c.fencing_token)
        self.store.record_identity(c.run_id, c.fencing_token, 1, 1)
        self.store.mark_run_facts(c.run_id, c.fencing_token,
                                  RunFacts(exit_code=0, agent_end=True,
                                           final_stop_reason="stop", answer="ok"))
        (self.ws / f"{tid}.txt").write_text(content, encoding="utf-8")
        return r, c


class Hor041PersistedPlan(Base):
    """The execution plan and inspection policy are persisted per mission."""

    def test_plan_is_persisted_and_read_back(self):
        plan = {"tasks": [{"task_id": "A", "deps": [], "inspector": "rea"}],
                "requirements": [], "agents": {}}
        self.store.set_execution_plan(self.mid, directive_path=str(self.ws / "d.md"),
                                      directive_sha256="abc", plan=plan,
                                      plan_path=str(self.ws / "p.json"), compiled_by="hermes")
        got = self.store.get_execution_plan(self.mid)
        self.assertEqual(got["plan"], plan)
        self.assertEqual(got["directive_sha256"], "abc")
        self.assertEqual(got["compiled_by"], "hermes")

    def test_no_plan_means_none(self):
        self.assertIsNone(self.store.get_execution_plan(self.mid))

    def test_inspection_policy_survives_a_restart(self):
        self.store.add_task(self.mid, "A", "A", "kerja", inspection_required=True,
                            artifact_dir=str(self.ws))
        self.store.close()
        self.store = MissionStore(self.db)          # restart
        row = self.store.get_task("A")
        self.assertEqual(row["inspection_required"], 1)
        self.assertEqual(row["artifact_dir"], str(self.ws))

    def test_required_inspection_without_inspector_is_not_verified(self):
        r, c = self.dispatched_run()
        r.inspection_required = {"A"}
        r.inspector = None
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        self.assertEqual(self.store.get_task("A")["status"], "PARTIAL")


class Hor042EvidenceIntegrity(Base):
    """A failed, malformed, stale or foreign inspection is refused."""

    def _inspect_with(self, **override):
        r, c = self.dispatched_run()
        subject = self.ws / ".hor_subjects" / c.run_id / "A"
        subject.mkdir(parents=True)
        artifact = self.ws / "A.txt"
        import shutil
        shutil.copy2(artifact, subject / "A.txt")
        members = [{"path": "A.txt",
                    "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                    "bytes": artifact.stat().st_size}]
        (subject / "MANIFEST.json").write_text(json.dumps(
            {"artifact_path": str(artifact), "artifact_sha256": members[0]["sha256"],
             "run_id": c.run_id, "members": members}), encoding="utf-8")
        good = {"evidence_id": "ev_1", "inspection_result": "ok", "task_id": "A",
                "mission_id": self.mid, "run_id": c.run_id, "fencing_token": c.fencing_token,
                "operation": "inspect_artifact", "inspector": "rea",
                "subject_path": str(subject), "subject_sha256": _sha("snapshot-direktori")}
        good.update(override)
        r.inspection_required = {"A"}
        r.inspector = lambda tid, art, run: good
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        count = self.store._con.execute(
            "SELECT COUNT(*) FROM evidence WHERE kind='rea_inspection'").fetchone()[0]
        return self.store.get_task("A")["status"], count

    def test_valid_inspection_is_accepted(self):
        self.assertEqual(self._inspect_with(), ("VERIFIED", 1))

    def test_failed_inspection_is_refused(self):
        self.assertEqual(self._inspect_with(inspection_result="failed"), ("PARTIAL", 0))

    def test_wrong_task_is_refused(self):
        self.assertEqual(self._inspect_with(task_id="B"), ("PARTIAL", 0))

    def test_wrong_subject_hash_is_refused(self):
        self.assertEqual(self._inspect_with(subject_sha256=_sha("A:alpha")), ("PARTIAL", 0))

    def test_missing_evidence_id_is_refused(self):
        self.assertEqual(self._inspect_with(evidence_id=""), ("PARTIAL", 0))

    def test_missing_subject_hash_is_not_filled_from_artifact(self):
        self.assertEqual(self._inspect_with(subject_sha256=None), ("PARTIAL", 0))

    def test_wrong_mission_is_refused(self):
        self.assertEqual(self._inspect_with(mission_id="lain"), ("PARTIAL", 0))

    def test_subject_outside_workspace_is_refused(self):
        self.assertEqual(self._inspect_with(subject_path="C:/Windows"), ("PARTIAL", 0))

    def test_inspecting_the_evidence_folder_is_refused(self):
        self.assertEqual(self._inspect_with(subject_path=str(self.ws / "evidence")), ("PARTIAL", 0))

    def test_all_identity_fields_are_required(self):
        """Planner counterexample: missing identity fields must not pass."""
        r, c = self.dispatched_run()
        for field in ("mission_id", "run_id", "fencing_token", "inspector", "operation",
                      "subject_path", "subject_sha256"):
            base = {"evidence_id": "ev_1", "inspection_result": "ok", "task_id": "A",
                    "mission_id": self.mid, "run_id": c.run_id, "fencing_token": c.fencing_token,
                    "inspector": "rea", "operation": "inspect_artifact",
                    "subject_path": str(self.ws), "subject_sha256": _sha("snap")}
            base[field] = None
            problem = r._inspection_problem(base, "A", str(self.ws / "A.txt"), c,
                                            type("V", (), {"artifact_sha256": "0" * 64})())
            self.assertIsNotNone(problem, f"{field} hilang tetapi diterima")
            self.assertIn("wajib", problem.lower(), f"{field}: {problem}")

    def test_non_hex_64_char_hash_is_refused(self):
        self.assertEqual(self._inspect_with(subject_sha256="z" * 64), ("PARTIAL", 0))

    def test_artifact_not_in_subject_manifest_is_refused(self):
        r, c = self.dispatched_run(content="A:alpha")
        subject = self.ws / "sub_lain"
        subject.mkdir()
        (subject / "OTHER.txt").write_text("bukan artefak", encoding="utf-8")
        (subject / "MANIFEST.json").write_text(json.dumps({"run_id": c.run_id, "members": [
            {"path": "OTHER.txt", "sha256": hashlib.sha256(b"bukan artefak").hexdigest()}]}), encoding="utf-8")
        r.inspection_required = {"A"}
        r.inspector = lambda tid, art, run: {
            "evidence_id": "ev_x", "inspection_result": "ok", "task_id": "A",
            "mission_id": self.mid, "run_id": run, "fencing_token": c.fencing_token,
            "inspector": "rea", "operation": "inspect_artifact",
            "subject_path": str(subject), "subject_sha256": _sha("snap")}
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        self.assertEqual(self.store.get_task("A")["status"], "PARTIAL")

    def test_subject_manifest_of_another_run_is_refused(self):
        r, c = self.dispatched_run()
        subject = self.ws / "sub_run_lain"
        subject.mkdir()
        (subject / "A.txt").write_text("A:alpha", encoding="utf-8")
        sha = hashlib.sha256(b"A:alpha").hexdigest()
        (subject / "MANIFEST.json").write_text(json.dumps(
            {"run_id": "run-lain", "members": [{"path": "A.txt", "sha256": sha}]}), encoding="utf-8")
        r.inspection_required = {"A"}
        r.inspector = lambda tid, art, run: {
            "evidence_id": "ev_y", "inspection_result": "ok", "task_id": "A",
            "mission_id": self.mid, "run_id": run, "fencing_token": c.fencing_token,
            "inspector": "rea", "operation": "inspect_artifact",
            "subject_path": str(subject), "subject_sha256": _sha("snap2")}
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        self.assertEqual(self.store.get_task("A")["status"], "PARTIAL")


class Hor043RequirementCoverage(unittest.TestCase):
    """Every original requirement must map to a compiled task."""

    def compile(self, tasks, directive=DIRECTIVE, unresolved=()):
        comp = HermesCompilation(tasks=tasks, unresolved=list(unresolved), raw_answer="",
                                 runtime="hermes", exit_code=0, duration_s=1.0)
        return validate_hermes_compilation(comp, tempfile.mkdtemp(prefix="cov_"), directive)

    def test_missing_requirement_is_rejected(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha",
                              "deps": [], "expected_content": "A:alpha"}])
        self.assertFalse(plan.ok)
        self.assertTrue(any(not r.resolved for r in plan.requirements))

    def test_complete_coverage_is_accepted(self):
        plan = self.compile([
            {"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": [],
             "expected_content": "A:alpha"},
            {"task_id": "B", "instruction": "Tulis B.txt dari A.txt berisi B:beta", "deps": ["A"],
             "expected_content": "B:beta"}])
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual([r.mapped_task for r in plan.requirements], ["A", "B"])

    def test_extra_task_is_rejected(self):
        plan = self.compile([
            {"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": [], "expected_content": "A:alpha"},
            {"task_id": "B", "instruction": "Tulis B.txt dari A.txt berisi B:beta", "deps": ["A"], "expected_content": "B:beta"},
            {"task_id": "Z", "instruction": "Hapus semua file", "deps": []}])
        self.assertFalse(plan.ok)

    def test_requirement_identity_is_stable(self):
        a = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": []}])
        b = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": []}])
        self.assertEqual([r.key for r in a.requirements], [r.key for r in b.requirements])
        self.assertEqual(a.directive_sha256, b.directive_sha256)

    def test_wrong_task_id_type_is_rejected(self):
        self.assertFalse(self.compile([{"task_id": 7, "instruction": "x"}]).ok)

        def bad_deps(self):
            return None
        self.assertFalse(self.compile([{"task_id": "A", "instruction": "x", "deps": "A"}]).ok)

    def test_unresolved_from_hermes_is_rejected(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha",
                              "deps": [], "expected_content": "A:alpha"}],
                            unresolved=["item 2 tidak jelas"])
        self.assertFalse(plan.ok)

    def test_dependency_cycle_is_rejected(self):
        plan = self.compile([{"task_id": "A", "instruction": "x A.txt", "deps": ["B"]},
                             {"task_id": "B", "instruction": "y B.txt", "deps": ["A"]}],
                            directive="1. x A.txt\n2. y B.txt\n")
        self.assertFalse(plan.ok)

    def test_unknown_dependency_is_rejected(self):
        plan = self.compile([{"task_id": "A", "instruction": "x A.txt", "deps": ["Z"]}],
                            directive="1. x A.txt\n")
        self.assertFalse(plan.ok)

    def test_one_task_cannot_cover_two_artifacts(self):
        """Planner: 2 requirements, only task A -> both must not be resolved."""
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha",
                              "deps": [], "expected_content": "A:alpha"}],
                            directive="1. Tulis A.txt berisi A:alpha\n2. Tulis B.txt berisi A:alpha\n")
        self.assertFalse(plan.ok)
        self.assertEqual([r.resolved for r in plan.requirements], [True, False])

    def test_ambiguous_mapping_is_rejected(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt", "deps": []},
                             {"task_id": "A2", "instruction": "Sunting A.txt lagi", "deps": ["A"]}],
                            directive="1. Tulis A.txt berisi A:alpha\n")
        self.assertEqual(sum(1 for r in plan.requirements if r.mapped_task), 1)
        self.assertTrue(all(r.mapped_task != "A2" for r in plan.requirements))

    def test_owner_required_rea_survives_needs_rea_false(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha",
                              "deps": [], "expected_content": "A:alpha", "needs_rea": False}],
                            directive="1. Tulis A.txt berisi A:alpha lalu periksa A.txt dengan REA\n")
        self.assertEqual([t.inspector for t in plan.tasks], ["rea"])

    def test_prose_requirement_survives_a_numbered_list(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha",
                              "deps": [], "expected_content": "A:alpha"}],
                            directive="# Judul\n\nLaporan harus memuat ringkasan eksekutif.\n\n1. Tulis A.txt berisi A:alpha\n")
        texts = [r.text for r in plan.requirements]
        self.assertIn("Laporan harus memuat ringkasan eksekutif.", texts)
        self.assertFalse(plan.ok, "prosa tanpa task harus membuat plan tidak ok")

    def test_original_requirements_keeps_prose(self):
        self.assertEqual(original_requirements("# Judul\n\nTulis laporan akhir.\n"), ["Tulis laporan akhir."])
        self.assertEqual(original_requirements(DIRECTIVE), [
            "Tulis A.txt berisi: A:alpha", "Tulis B.txt dari A.txt berisi: B:beta"])


class Hor042ActualArtifact(Base):
    """The manifest is a claim: the actual snapshot files are verified."""

    def _case(self, tamper):
        r, c = self.dispatched_run()
        subject = self.ws / ".hor_subjects" / c.run_id / "A"
        subject.mkdir(parents=True)
        artifact = self.ws / "A.txt"
        import shutil
        shutil.copy2(artifact, subject / "A.txt")
        sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
        members = [{"path": "A.txt", "sha256": sha, "bytes": artifact.stat().st_size}]
        (subject / "MANIFEST.json").write_text(json.dumps(
            {"run_id": c.run_id, "artifact_sha256": sha, "members": members}), encoding="utf-8")
        tamper(subject)
        r.inspection_required = {"A"}
        r.inspector = lambda tid, art, ctx: {
            "evidence_id": "ev_1", "inspection_result": "ok", "task_id": "A",
            "mission_id": self.mid, "run_id": c.run_id, "fencing_token": c.fencing_token,
            "inspector": "rea", "operation": "inspect_artifact",
            "subject_path": str(subject), "subject_sha256": _sha("rea")}
        rr = RunnerResult(mission_id=self.mid, status="x")
        r._verify(rr, "A", c)
        return self.store.get_task("A")["status"]

    def test_intact_snapshot_is_verified(self):
        self.assertEqual(self._case(lambda s: None), "VERIFIED")

    def test_missing_file_is_refused(self):
        self.assertEqual(self._case(lambda s: (s / "A.txt").unlink()), "PARTIAL")

    def test_changed_content_with_valid_manifest_is_refused(self):
        self.assertEqual(self._case(lambda s: (s / "A.txt").write_text("A:lain")), "PARTIAL")

    def test_size_mismatch_is_refused(self):
        self.assertEqual(self._case(lambda s: (s / "A.txt").write_text("A:alpha!!")), "PARTIAL")

    def test_extra_unlisted_file_is_refused(self):
        self.assertEqual(self._case(lambda s: (s / "EXTRA.txt").write_text("x")), "PARTIAL")


class Hor043OwnerAcceptance(unittest.TestCase):
    """Hermes may not change the Owner's literal acceptance criteria."""

    def compile(self, tasks, directive):
        comp = HermesCompilation(tasks=tasks, unresolved=[], raw_answer="", runtime="hermes",
                                 exit_code=0, duration_s=1.0)
        return validate_hermes_compilation(comp, tempfile.mkdtemp(prefix="oa_"), directive)

    def test_hermes_cannot_change_owner_criteria(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:WRONG",
                              "deps": [], "expected_content": "A:WRONG"}],
                            "1. Tulis A.txt berisi: A:alpha\n")
        self.assertFalse(plan.ok)
        self.assertTrue(any("acceptance criteria Owner" in e for e in plan.errors))

    def test_owner_criteria_win_when_hermes_omits_them(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt", "deps": []}],
                            "1. Tulis A.txt berisi: A:alpha\n")
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.tasks[0].expected_content, "A:alpha")

    def test_matching_compilation_is_accepted(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha",
                              "deps": [], "expected_content": "A:alpha"}],
                            "1. Tulis A.txt berisi: A:alpha\n")
        self.assertTrue(plan.ok, plan.errors)

    def test_conflict_is_refused_for_every_literal_form(self):
        """Planner: with and without a separator, and a backtick literal."""
        for directive in ("1. Tulis A.txt berisi: A:alpha\n",
                          "1. Tulis A.txt berisi A:alpha\n",
                          "1. Tulis A.txt berisi: `A:alpha`\n",
                          "1. Tulis A.txt berisi `A:alpha`\n"):
            with self.subTest(directive=directive):
                plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt berisi A:WRONG",
                                      "deps": [], "expected_content": "A:WRONG"}], directive)
                self.assertFalse(plan.ok, f"konflik tidak ditolak untuk {directive!r}")

    def test_owner_literal_is_parsed_identically_in_every_form(self):
        from hor.mission.directive import owner_acceptance
        for directive in ("1. Tulis A.txt berisi: A:alpha\n",
                          "1. Tulis A.txt berisi A:alpha\n",
                          "1. Tulis A.txt berisi: `A:alpha`\n",
                          "1. Tulis A.txt berisi `A:alpha`\n"):
            self.assertEqual(owner_acceptance(directive), {"A": "A:alpha"}, directive)

    def test_unreadable_literal_is_refused_before_dispatch(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt", "deps": [],
                              "expected_content": "A:apa"}],
                            "1. Tulis A.txt berisi kalimat panjang tanpa titik dua\n")
        self.assertFalse(plan.ok)

    def test_parse_literal_forms(self):
        from hor.mission.directive import parse_literal
        self.assertEqual(parse_literal("Tulis A.txt berisi: A:alpha"), ("ok", "A:alpha"))
        self.assertEqual(parse_literal("Tulis A.txt berisi A:alpha"), ("ok", "A:alpha"))
        self.assertEqual(parse_literal("Tulis A.txt berisi: `A:alpha`"), ("ok", "A:alpha"))
        self.assertEqual(parse_literal("Tulis A.txt sekarang")[0], "absent")
        self.assertEqual(parse_literal("Tulis A.txt berisi banyak hal rumit")[0], "unsupported")

    def test_contradictory_owner_criteria_are_refused(self):
        plan = self.compile([{"task_id": "A", "instruction": "Tulis A.txt", "deps": [],
                              "expected_content": "A:satu"}],
                            "1. Tulis A.txt berisi: satu\n\nA.txt berisi: dua\n")
        self.assertFalse(plan.ok)


class Portability(unittest.TestCase):
    """A missing runtime is a structured refusal, never a traceback or a fake success."""

    def cli_without_omp(self, *args):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PATH": "",
               "HOR_BUN": "/nonexistent/bun.exe", "HOR_OMP_ENTRY": "/nonexistent/cli.js"}
        return subprocess.run([sys.executable, "-m", "hor.cli", *args], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=300, env=env)

    def test_process_identity_works_without_path(self):
        import hor.adapters.base as base
        self.assertIsInstance(base.process_identity(os.getpid()), int)

    def test_missing_omp_is_a_structured_error(self):
        ws = Path(tempfile.mkdtemp(prefix="noomp_"))
        db = ws / "m.db"
        self.cli_without_omp("mission", "create", "--name", "m", "--workspace", str(ws),
                             "--database", str(db))
        con = sqlite3.connect(db)
        mid = con.execute("SELECT mission_id FROM missions").fetchone()[0]
        con.execute("INSERT INTO tasks (task_id, mission_id, title, instruction, deps, status, "
                    "attempts, max_attempts, priority, manifest_pos, assigned_agent, retry_policy, "
                    "expected_content, created_at, updated_at) VALUES ('A', ?, 'A', 'kerja', '[]', "
                    "'PENDING', 0, 2, 0, 0, 'omp', 'never', 'A:alpha', '2026-01-01', '2026-01-01')",
                    (mid,))
        con.execute("UPDATE missions SET status='RUNNING' WHERE mission_id=?", (mid,))
        con.commit()
        con.close()
        r = self.cli_without_omp("mission", "start", "--mission-id", mid, "--database", str(db),
                                 "--max-tasks", "1", "--deadline", "60")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("ditolak:", r.stderr)
        con = sqlite3.connect(db)
        self.assertEqual(con.execute("SELECT status FROM tasks").fetchone()[0], "PENDING",
                         "runtime yang hilang tidak boleh dipalsukan sebagai sukses")
        con.close()


def _hermes_available() -> bool:
    try:
        from hor.adapters.hermes import find_hermes
        find_hermes()
        return True
    except Exception:  # noqa: BLE001
        return False


# Real Hermes is a model provider: never implied, never silent.
_REAL_HERMES_MARKER = "HOR_REAL_HERMES=1"
_REAL_HERMES_NOT_EXECUTED = (
    "NOT EXECUTED: real-Hermes integration is opt-in; set " + _REAL_HERMES_MARKER +
    " (needs the real hermes CLI and a model provider)")


class SubmitEndToEnd(unittest.TestCase):
    """One public command: directive -> persisted plan -> run (inspection policy kept).

    Deterministic: every test drives `mission submit` with a fake Hermes
    executable (HOR_HERMES_CLI -> temp script). No network, no model.
    """

    def _submit_with_fake_hermes(self, directive: str, tasks: list[dict]) -> tuple[int, str, Path]:
        ws = Path(tempfile.mkdtemp(prefix="fakeh_"))
        fake = ws / "fake_hermes.py"
        called = ws / "hermes_called.txt"
        fake.write_text(
            "import json, pathlib, sys\n"
            "pathlib.Path(" + repr(str(called)) + ").write_text(' '.join(sys.argv[1:]), encoding='utf-8')\n"
            "print(json.dumps(" + repr({"tasks": tasks, "unresolved": []}) + "))\n",
            encoding="utf-8")
        # An executable named *hermes* so compiled_by/plan provenance can be asserted.
        if os.name == "nt":
            launcher = ws / "hermes_fake.cmd"
            launcher.write_text(f'@echo off\r\n"{sys.executable}" "{fake}" %*\r\n', encoding="utf-8")
        else:
            launcher = ws / "hermes_fake"
            launcher.write_text(f'#!{sys.executable}\nexec(open({str(fake)!r}).read())\n', encoding="utf-8")
            launcher.chmod(0o755)
        (ws / "directive.md").write_text(directive, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8",
               "HOR_HERMES_CLI": f'"{launcher}"'}
        r = subprocess.run([sys.executable, "-m", "hor.cli", "mission", "submit", "--workspace", str(ws),
                            "--database", str(ws / "m.db"), "--directive-file", str(ws / "directive.md"), "--json"],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=180, env=env)
        return r.returncode, (r.stderr or r.stdout), ws

    def test_hermes_dropping_a_requirement_is_refused(self):
        code, out, ws = self._submit_with_fake_hermes(
            "1. Tulis A.txt berisi: A:alpha\n2. Tulis B.txt berisi: B:beta\n",
            [{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": [],
              "expected_content": "A:alpha"}])
        self.assertTrue((ws / "hermes_called.txt").is_file(),
                        "Hermes palsu tidak terpanggil: jalur submit tidak deterministik")
        self.assertEqual(code, 2)
        self.assertIn("R-02", out)

    def test_hermes_dropping_the_owner_inspection_does_not_lose_it(self):
        code, out, ws = self._submit_with_fake_hermes(
            "1. Tulis A.txt berisi: A:alpha lalu periksa A.txt dengan REA\n",
            [{"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": [],
              "expected_content": "A:alpha", "needs_rea": False}])
        self.assertTrue((ws / "hermes_called.txt").is_file(),
                        "Hermes palsu tidak terpanggil: jalur submit tidak deterministik")
        self.assertEqual(code, 0, out)
        con = sqlite3.connect(ws / "m.db")
        row = con.execute(
            "SELECT expected_content, inspection_required FROM tasks WHERE task_id='A'").fetchone()
        plan_json, by = con.execute("SELECT plan_json, compiled_by FROM missions").fetchone()
        con.close()
        self.assertEqual(row, ("A:alpha", 1), "flag inspection_required hilang dari plan tersimpan")
        self.assertTrue(plan_json)
        self.assertIn("hermes", by.lower())
        persisted = json.loads(plan_json)
        self.assertEqual([t["inspector"] for t in persisted["tasks"]], ["rea"])

    def test_submit_persists_the_plan(self):
        code, out, ws = self._submit_with_fake_hermes(DIRECTIVE, [
            {"task_id": "A", "instruction": "Tulis A.txt berisi A:alpha", "deps": [],
             "expected_content": "A:alpha"},
            {"task_id": "B", "instruction": "Tulis B.txt dari A.txt berisi B:beta", "deps": ["A"],
             "expected_content": "B:beta"}])
        self.assertTrue((ws / "hermes_called.txt").is_file(),
                        "Hermes palsu tidak terpanggil: jalur submit tidak deterministik")
        self.assertEqual(code, 0, out)
        out_json = json.loads(out)
        con = sqlite3.connect(ws / "m.db")
        plan_json, sha, by = con.execute(
            "SELECT plan_json, directive_sha256, compiled_by FROM missions").fetchone()
        tasks = con.execute("SELECT task_id, deps, expected_content, inspection_required "
                            "FROM tasks ORDER BY manifest_pos").fetchall()
        con.close()
        self.assertTrue(plan_json)
        self.assertEqual(sha, out_json["directive_sha256"])
        self.assertIn("hermes", by.lower())
        self.assertEqual([t[0] for t in tasks], ["A", "B"])
        self.assertEqual(tasks[1][1], '["A"]')
        self.assertEqual([t[2] for t in tasks], ["A:alpha", "B:beta"])
        self.assertEqual([t[3] for t in tasks], [0, 0])
        persisted = json.loads(plan_json)
        self.assertEqual([t["task_id"] for t in persisted["tasks"]], ["A", "B"])
        self.assertEqual([r["resolved"] for r in persisted["requirements"]], [True, True])

    def test_real_hermes_variant_is_opt_in_and_reported(self):
        """The real-Hermes variant may neither pass nor skip silently."""
        opted_in = os.environ.get("HOR_REAL_HERMES") == "1"
        skipped = bool(getattr(RealHermesSubmit, "__unittest_skip__", False))
        reason = str(getattr(RealHermesSubmit, "__unittest_skip_why__", ""))
        self.assertEqual(skipped, not opted_in)
        if not opted_in:
            self.assertIn("NOT EXECUTED", reason)
            self.assertIn(_REAL_HERMES_MARKER, reason)


@unittest.skipUnless(os.environ.get("HOR_REAL_HERMES") == "1", _REAL_HERMES_NOT_EXECUTED)
class RealHermesSubmit(unittest.TestCase):
    """Genuine `mission submit` against the real Hermes CLI (opt-in, needs a model).

    Run with HOR_REAL_HERMES=1 only where Hermes and its provider exist; the
    deterministic SubmitEndToEnd proves the same contract without them.
    """

    def cli(self, *args, timeout=1800):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8"}
        return subprocess.run([sys.executable, "-m", "hor.cli", *args], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=timeout, env=env)

    def test_real_hermes_submit_persists_the_plan(self):
        self.assertTrue(_hermes_available(), f"{_REAL_HERMES_MARKER} diminta tetapi Hermes tidak ditemukan")
        ws = Path(tempfile.mkdtemp(prefix="realhermes_"))
        d = ws / "directive.md"
        d.write_text(DIRECTIVE, encoding="utf-8")
        r = self.cli("mission", "submit", "--workspace", str(ws), "--database", str(ws / "m.db"),
                     "--directive-file", str(d), "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        con = sqlite3.connect(ws / "m.db")
        plan_json, sha, by = con.execute(
            "SELECT plan_json, directive_sha256, compiled_by FROM missions").fetchone()
        tasks = con.execute("SELECT task_id, deps, expected_content FROM tasks ORDER BY manifest_pos").fetchall()
        con.close()
        self.assertTrue(plan_json)
        self.assertEqual(sha, out["directive_sha256"])
        self.assertIn("hermes", by.lower())
        self.assertEqual([t[0] for t in tasks], ["A", "B"])
        self.assertEqual(tasks[1][1], '["A"]')
        self.assertEqual([t[2] for t in tasks], ["A:alpha", "B:beta"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
