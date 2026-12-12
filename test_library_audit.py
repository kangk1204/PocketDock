import unittest
from unittest.mock import patch

from library_audit import (
    compare_groups,
    partition_stats,
    representatives,
    scores_for,
    trace,
)


def member(cid, group=0):
    return {
        "id": cid,
        "group": group,
        "smiles": "CCO",
        "scaffold": cid,
        "centrality": 1,
        "neighbors": [],
        "leaf": 0,
    }


class AuditTests(unittest.TestCase):
    def test_join_checks_identity_and_status(self):
        rows = [member("a"), member("b")]
        valid = [("b", "failed", None), ("a", "accepted", -3)]
        self.assertEqual(scores_for(rows, valid), {"a": -3, "b": None})
        for bad in (
            ("b", "accepted", 1),
            ("x", "accepted", 1),
            ("a", "accepted", None),
            ("a", "accepted", float("nan")),
            ("a", "excluded", 1),
        ):
            with self.assertRaises(ValueError):
                scores_for(rows, [valid[0], bad])

    def test_representative_excludes_self_and_invalid_peers(self):
        rows = [member("b"), member("a"), member("c"), member("d", 1)]
        result = representatives(rows, {"a": -9, "b": -5, "c": None, "d": None})
        self.assertEqual(result["mae"], 4)
        self.assertEqual(result["invalid_leaders"], 1)
        self.assertEqual(result["comparable"], 1)
        self.assertIsNone(result["rho"])

    def test_variance_and_leave_one_out(self):
        stats, errors = partition_stats([1, 3, 5], [0, 0, 1])
        self.assertEqual(errors, {0: 2, 1: 2})
        self.assertAlmostEqual(stats["within_variance"], 2 / 3)
        self.assertAlmostEqual(stats["between_variance"], 2)
        self.assertEqual(stats["singletons"], 1)

    def test_comparisons_use_common_subset_and_exact_reference(self):
        rows = [member(x) for x in "abcde"]
        refs = {r["id"]: dict(r, pharm_group=0) for r in rows}
        refs["e"]["smiles"] = "CCC"
        refs["d"]["pharm_group"] = None
        refs["c"]["pharm_group"] = 1
        c = compare_groups(rows, {"a": 1, "b": 3, "c": 5, "d": 7, "e": 9}, refs)
        self.assertEqual((c["matched"], c["valid"], c["common"]), (3, 3, 2))
        self.assertEqual(c["partitions"]["both"]["common_mae"], 2)
        self.assertEqual(c["partitions"]["overall"]["common_mae"], 1.5)

    def test_miss_categories_are_disjoint(self):
        rows = [member(k, g) for k, g in zip("abcde", [0, 1, 0, 1, 2])]

        def plan(*args):
            self.assertEqual((yield rows[0], "first"), -1)
            self.assertIsNone((yield rows[1], "second"))

        with patch("library_audit.hierarchy_plan", plan):
            t = trace(
                rows,
                {"a": -1, "b": None, "c": -3, "d": -4, "e": -5},
                set("acde"),
                2,
                42,
            )
        self.assertEqual(t["hierarchy"]["recall"], 0.25)
        self.assertEqual((t["unvisited"], t["unscored"], t["within"]), (1, 1, 1))
