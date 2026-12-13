"""Regression cases for panel integrity and interpretation, all offline."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import library_activity as activity
import library_catalog as catalog
import library_runs as runs
from library_search import POLICY, SEEDS, replay_times, reportable_replay
from tools.benchmark_parallel import paired_summary


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            dict(
                cid=str(i),
                status="accepted",
                tier="matched",
                pose_key=str(i),
                result_structure="ABCD",
                result_pocket=10,
                energy=i - 20,
                scaffold=str(i),
            )
            for i in range(20)
        ]
        self.ki = {str(i): [1000 if i < 5 else 10000] for i in range(20)}

    def test_exact_cutoffs_and_ambiguous_measurement(self):
        result = activity.evaluate(self.rows, self.ki)
        self.assertEqual(
            (result["hits"], result["top_count"], result["active"], result["ef5"]),
            (1, 1, 5, 4),
        )
        self.assertEqual(result["active_scaffold_recall"], 0.2)
        self.ki["0"].append(10000)
        self.assertIsNone(activity.evaluate(self.rows, self.ki)["ef5"])

    def test_no_mixed_sites_or_arbitrary_boundary_ties(self):
        for change, reason in [
            ({"result_pocket": 2}, "mixed_sites"),
            ({"result_structure": "EFGH"}, "mixed_sites"),
            ({"energy": -19}, "tied_cutoff"),
        ]:
            with self.subTest(change=change):
                rows = [self.rows[0] | change] + self.rows[1:]
                result = activity.evaluate(rows, self.ki)
                self.assertEqual(result["reason"], reason)
                self.assertIsNone(result["ef5"])

    def test_matched_unique_finite_pairs_only(self):
        for change in [
            dict(status="failed"),
            dict(energy=float("nan")),
            dict(energy=None),
            dict(tier="review"),
            dict(tier="quarantined"),
            dict(pose_key="other"),
        ]:
            result = activity.evaluate([self.rows[0] | change] + self.rows[1:], self.ki)
            self.assertEqual(result["paired"], 19)
            self.assertIsNone(result["ef5"])
        with self.assertRaises(ValueError):
            activity.evaluate(self.rows + self.rows[:1], self.ki)

    def test_old_or_unbound_activity_does_not_follow_a_retried_job(self):
        run = dict(id="job", status="complete", request="{}", context="site", updated=1)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(runs, "RUNS", Path(tmp)),
        ):
            saved = Path(tmp) / "job" / "activity.json"
            saved.parent.mkdir()
            for text in ["{", "{}", '{"ef5":10}']:
                saved.write_text(text)
                self.assertFalse(runs.cached_activity(run))
            saved.write_text(
                json.dumps(dict(binding=runs.activity_binding(run), ef5=1))
            )
            self.assertEqual(runs.cached_activity(run)["ef5"], 1)
            for change in [
                dict(status="running"),
                dict(context="other"),
                dict(updated=2),
                dict(request="changed"),
            ]:
                self.assertFalse(runs.cached_activity(run | change))


class PanelIntegrityTests(unittest.TestCase):
    def test_snapshot_checked_on_first_read(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(catalog, "DIR", Path(tmp)),
        ):
            raw = b'{"rows":[]}'
            version = hashlib.sha256(raw).hexdigest()[:16]
            p = Path(tmp) / (version + ".json")
            p.write_bytes(raw)
            self.assertEqual(catalog.snapshot.__wrapped__(version), dict(rows=[]))
            p.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                catalog.snapshot.__wrapped__(version)

    def test_checkpoint_cannot_introduce_scores_or_out_of_sample_ids(self):
        items = [dict(id="a"), dict(id="b")]
        req = dict(strategy="diverse", budget=1, pocket=1)
        row = dict(cid="a", status="excluded", energy=None)
        runs.check_outcomes(req, items, [row])
        for patch_ in [
            dict(cid="b"),
            dict(energy=-5),
            dict(status="accepted"),
            dict(pose="pose"),
            dict(status="unknown"),
        ]:
            with self.assertRaises(ValueError):
                runs.check_outcomes(req, items, [row | patch_])
        with self.assertRaises(ValueError):
            runs.check_outcomes(req, [], [])

    def test_cache_and_overlapping_tasks_are_not_summed(self):
        rows = [dict(cid="a", stage="dock", seconds=4.0)]
        self.assertEqual(replay_times({}, rows), {"a": 4})
        self.assertIsNone(replay_times(dict(execution=dict(workers=2)), rows))
        self.assertIsNone(replay_times({}, [rows[0] | dict(stage="캐시")]))
        self.assertIsNone(replay_times({}, [rows[0] | dict(seconds=float("inf"))]))

    def test_minimum_coverage_and_five_distinct_seeds(self):
        record = dict(
            policy=POLICY,
            panel=500,
            valid=400,
            top=25,
            budget=150,
            passed=True,
            runs=[dict(seed=seed, recall=1) for seed in SEEDS],
        )
        self.assertTrue(reportable_replay(record))
        for change in [
            dict(top=1, valid=1),
            dict(valid=399),
            dict(budget=25),
            dict(runs=record["runs"][:1] * 5),
            dict(runs=[dict(seed=seed, recall=float("nan")) for seed in SEEDS]),
        ]:
            self.assertFalse(reportable_replay(record | change))

    def test_pairing_separates_observed_overlap_and_rejects_bad_comparisons(self):
        a = dict(
            target="A",
            pocket=1,
            size=10,
            strength=2,
            cpu_percent=50,
            available=8,
            panel_sha256="panel",
            library="version",
            rc="rc",
            os="os",
            engine=dict(cpu=4),
            repeat=1,
            layout=dict(mode="serial", workers=1),
            concurrency=1,
            wall=10,
            digest="hash",
        )
        b = a | dict(layout=dict(mode="auto", workers=2), wall=8)
        (result,) = paired_summary(
            [a, b, a | dict(repeat=2), b | dict(repeat=2, concurrency=2, wall=6)]
        )
        self.assertEqual((result["pairs"], result["overlap_pairs"]), (2, 1))
        self.assertAlmostEqual(result["median_reduction_pct"], 30)
        for change in [
            dict(wall=float("nan")),
            dict(engine={"pipeline": "other"}),
            dict(digest="bad"),
            dict(pocket=2),
            dict(concurrency=3),
            dict(repeat=2),
            dict(layout=a["layout"]),
        ]:
            with self.assertRaises(ValueError):
                list(paired_summary([a, b | change]))
