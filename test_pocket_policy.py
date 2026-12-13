from copy import deepcopy
import random
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError

import app
import library_api
import pocket_policy
import quality
import repeat_api
from tools.audit_pocket_policies import evaluate


class PocketPolicyTests(TestCase):
    def test_one_limit_at_a_time(self):
        pocket = dict(kind="AF2", method="prank", label="A", score=.4, confidence=80, residues="a b c d e")
        quality.catalog_check(pocket, "af2-score")
        quality.catalog_check(dict(pocket, score=.5, confidence=70), "af2-confidence")
        for arm in pocket_policy.LIMITS:
            with self.assertRaises(quality.Excluded):
                quality.catalog_check(dict(pocket, confidence=70), arm)
            with self.assertRaises(quality.Excluded):
                quality.catalog_check(dict(pocket, score=.5, confidence=float("nan")), arm)
            with self.assertRaises(quality.Excluded):
                quality.catalog_check(dict(pocket, kind="PDB"), arm)
        self.assertEqual(quality.MIN_RESIDUE_PLDDT, 60)

    def test_gate_and_mode_constraints(self):
        req = dict(accession="Q02413", mode="auto", format="smiles", ligand="CCO", quality_policy="af2-score")
        with self.assertRaisesRegex(ValueError, "독립 검증"):
            app.submit(app.Run(**req))
        with self.assertRaises(HTTPException):
            repeat_api.retarget("workbench", req, "O60885", None)
        with self.assertRaises(ValidationError) as caught:
            library_api.Batch(quality_policy="af2-score")
        self.assertIn(("quality_policy",), [e["loc"] for e in caught.exception.errors()])
        with patch.object(pocket_policy, "RELEASED", frozenset({"af2-score"})):
            for mode in ("manual", "all"):
                with self.assertRaises(ValueError):
                    pocket_policy.check(dict(req, mode=mode))
            with self.assertRaises(ValueError):
                pocket_policy.check(req, panel=True)
            with patch.object(app, "coverage", return_value={"passed":1}):
                with self.assertRaises(HTTPException):
                    app.submit(app.Run(**req))
        self.assertEqual(pocket_policy.caption({}), "미기록")
        self.assertEqual(pocket_policy.check({}), "standard")

    def paired(self, n):
        cases = []
        pairs = {}
        for i in range(n):
            cases.append(dict(accession=str(i+1), homology_group=str(i), split="holdout",
                              arm="af2-score", reference_pdb="fixture", reference_ligand="fixture",
                              mapping_digest="fixture", af2_standard_passed=0, budget=1,
                              pool=[1, 2], random_seed=i, reference_sites=[1]))
            observed = dict(attempted=[1], valid=[1], clashes=0, representative_rmsd_A=1., seconds=1)
            pick = random.Random(i).sample([1, 2], 1)
            pairs["af2-score/" + str(i+1)] = dict(policy=observed, random=dict(observed, attempted=pick, valid=pick))
        return dict(version=pocket_policy.VERSION, cases=cases), pairs

    def test_no_leakage_missing_targets_or_mismatched_budget(self):
        manifest, pairs = self.paired(30)
        self.assertFalse(evaluate(*self.paired(29))["af2-score"]["passes"])
        result = evaluate(*self.paired(100))
        self.assertTrue(result["af2-score"]["passes"])
        self.assertFalse(result["af2-confidence"]["passes"])
        for arm in pairs.values():
            arm["policy"] = arm["random"]
        self.assertFalse(evaluate(manifest, pairs)["af2-score"]["passes"])
        other = deepcopy(manifest)
        other["cases"].append(dict(other["cases"][0], split="development"))
        with self.assertRaises(ValueError):
            evaluate(other, pairs)
        with self.assertRaises(ValueError):
            evaluate(manifest, dict(pairs, extra={}))
        pairs["af2-score/1"]["random"]["attempted"] = []
        with self.assertRaises(ValueError):
            evaluate(manifest, pairs)
