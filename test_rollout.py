import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent
BEFORE = json.loads((ROOT / "stalled.example.json").read_text())
AFTER = json.loads((ROOT / "recovered.example.json").read_text())


class RolloutCLI(unittest.TestCase):
    def setUp(self):
        self.before = copy.deepcopy(BEFORE)
        self.after = copy.deepcopy(AFTER)

    def run_lab(self, *, verify=False, deployment="checkout", raw=None):
        with tempfile.TemporaryDirectory() as work:
            case = Path(work) / "before.json"
            case.write_text(raw if raw is not None else json.dumps(self.before))
            argv = [sys.executable, "-B", str(ROOT / "rollout.py"), str(case),
                    "--namespace", "sandbox", "--deployment", deployment]
            if verify:
                after = case.with_name("after.json")
                after.write_text(json.dumps(self.after))
                argv += ["--after", str(after)]
            result = subprocess.run(argv, cwd=work, capture_output=True, text=True, timeout=5)
            self.assertEqual(case.read_text(), raw if raw is not None else json.dumps(self.before))
        return result, json.loads(result.stdout) if result.stdout else None

    def test_explicit_candidate_is_newest_eligible_not_newest_history(self):
        r, out = self.run_lab()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(out["plan"]["candidate"]["revision"], 5)
        self.assertEqual(out["plan"]["excluded"][0]["revision"], 6)

    def test_recovery_evidence_gives_new_revision_with_old_image(self):
        r, out = self.run_lab(verify=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(out["verification"], {"state": "recovery-evidence-passed", "reasons": []})

    def test_passing_replica_counts_do_not_replace_smoke_evidence(self):
        self.after["snapshot"]["smoke"] = "not-recorded"
        r, out = self.run_lab(verify=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("smoke", out["verification"]["reasons"][0])

    def test_wrong_digest_keeps_recovery_unverified(self):
        self.after["snapshot"]["image"] = self.before["snapshot"]["image"]
        r, out = self.run_lab(verify=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("digest", out["verification"]["reasons"][0])

    def test_replica_mismatch_even_with_passing_smoke(self):
        self.after["snapshot"]["ready"] = 2
        self.after["snapshot"]["available"] = 2
        r, out = self.run_lab(verify=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("desired count", out["verification"]["reasons"][0])

    def test_stale_generation_holds_back_plan(self):
        self.before["snapshot"]["observed_generation"] -= 1
        r, out = self.run_lab()
        self.assertEqual(r.returncode, 1)
        self.assertIn("has not observed", out["plan"]["reason"])
        self.assertIsNone(out["plan"]["candidate"])

    def test_paused_rollout_holds_back_plan(self):
        self.before["snapshot"]["paused"] = True
        r, out = self.run_lab()
        self.assertEqual(r.returncode, 1)
        self.assertIn("paused", out["plan"]["reason"])

    def test_initial_progress_does_not_imply_rollback(self):
        self.before["snapshot"]["progress"] = "progressing"
        r, out = self.run_lab()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(out["plan"]["state"], "no-candidate")

    def test_missing_or_incompatible_history_holds(self):
        self.before["history"] = [entry for entry in self.before["history"] if entry["revision"] != 5]
        r, out = self.run_lab()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(out["plan"]["reason"], "no eligible retained revision")

    def test_does_not_recommend_same_image_only(self):
        self.before["history"][0]["image"] = self.before["snapshot"]["image"]
        r, out = self.run_lab()
        self.assertEqual(r.returncode, 1)
        self.assertIn("same image", str(out["plan"]["excluded"]))

    def test_scope_mismatch_refuses_to_compare(self):
        r, out = self.run_lab(deployment="something-else")
        self.assertEqual(r.returncode, 2)
        self.assertIsNone(out)
        self.assertIn("explicitly selected workload", r.stderr)

    def test_after_scope_mismatch_refuses_to_compare(self):
        self.after["namespace"] = "different"
        r, out = self.run_lab(verify=True)
        self.assertEqual(r.returncode, 2)
        self.assertIsNone(out)
        self.assertIn("namespace", r.stderr)

    def test_duplicate_key_and_duplicate_revisions_reject(self):
        r, _ = self.run_lab(raw='{"namespace":"a","namespace":"b"}')
        self.assertEqual(r.returncode, 2)
        self.assertIn("duplicate key", r.stderr)
        self.before["history"].append(self.before["history"][0])
        r, _ = self.run_lab()
        self.assertEqual(r.returncode, 2)
        self.assertIn("duplicate revision", r.stderr)

    def test_boolean_cannot_pass_as_replicas(self):
        self.before["snapshot"]["desired"] = True
        r, _ = self.run_lab()
        self.assertEqual(r.returncode, 2)
        self.assertIn("expected an integer", r.stderr)

    def test_real_or_unpinned_image_rejected(self):
        self.before["snapshot"]["image"] = "busybox:latest"
        r, _ = self.run_lab()
        self.assertEqual(r.returncode, 2)
        self.assertIn("synthetic", r.stderr)


if __name__ == "__main__":
    unittest.main()
