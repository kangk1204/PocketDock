"""Regression tests for v4 curation, separated from live vendors and real trial data."""

from collections import Counter
from datetime import date
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
from fastapi import HTTPException
from openpyxl import load_workbook

import library_api as api
import library_catalog as catalog
import library_curation as policy
import library_qsar as qsar
import library_runs as runs
import library_sources as sources
import library_toxicity as toxicity


def prediction(**kwargs):
    return {
        "domain": True,
        "similarity": 0.41,
        "rf": 0.1,
        "hgb": 0.12,
        "warning": False,
        "high": False,
        "supports_priority": True,
    } | kwargs


def example(key, **kwargs):
    row = {
        "id": key,
        "name": key,
        "smiles": "CCO",
        "logS": -3,
        "sa": 10,
        "ro5": 0,
        "tags": ["drug"],
        "group": 1,
        "leaf": 0,
        "scaffold": key,
        "pharm_group": 1,
        "centrality": 0.5,
        "predictions": {},
        "tox": {},
        "human_use": [],
        "offers": [
            {
                "sku": "S1",
                "vendor": "Selleck Korea",
                "name": "x",
                "smiles": "CCO",
                "url": "https://www.selleck.kr/products/one.html",
                "checked": "2020-01-01",
            }
        ],
    } | kwargs
    row["assessments"] = {route: policy.assess(row, route) for route in policy.ROUTES}
    return row


def assessed(route="systemic", **kwargs):
    row = example("s", **kwargs)
    return dict(row, assessment=row["assessments"][route])


class CurationTests(TestCase):
    def test_age_and_vendor_identity(self):
        sample = example("s")["offers"][0]
        self.assertTrue(sources.fresh(sample, date(2020, 1, 31)))
        for today in (date(2019, 12, 31), date(2020, 2, 1)):
            self.assertFalse(sources.fresh(sample, today))
        self.assertFalse(sources.fresh({"checked": "?"}))
        conflicts = {sources.offer_key(sample): []}
        self.assertTrue(sources.quarantined(sample, conflicts))
        self.assertFalse(sources.quarantined(dict(sample, vendor="other"), conflicts))
        self.assertTrue(sources.quarantined(sample, {"S1": []}))

    def test_confirm_checks_product_and_explicit_stock(self):
        offer = example("s")["offers"][0]
        response = Mock(status_code=200, url=offer["url"])
        with patch.object(sources, "supplier_session") as session:
            session.return_value.get.return_value = response
            response.text = '<title>국내 재고 보유</title>"sku":"S1"<span id="value_purity">99.9%</span>'
            self.assertEqual(sources.confirm(offer)["purity"], "99.9%")
            self.assertIsNone(sources.confirm(dict(offer, sku="S2")))
            response.text = '<title>재고 확인 필요</title>"sku":"S1"'
            self.assertIsNone(sources.confirm(offer))

    def test_direct_records_override_predictions(self):
        positive = assessed(tox={"ames": [1]}, predictions={"ames": prediction()})
        self.assertEqual(positive["assessment"]["grade"], "E")
        self.assertTrue(policy.reasons(positive, "loose"))
        for key in ("clinical_failure", "ames", "herg_karim"):
            conflict = assessed(tox={key: [0, 1]})
            self.assertTrue(conflict["assessment"]["review"])
            self.assertTrue(policy.reasons(conflict, "loose"))
        self.assertTrue(
            policy.reasons(assessed(tox={"clinical_failure": [1]}), "standard")
        )
        self.assertFalse(policy.reasons(assessed(tox={"herg_karim": [1]}), "standard"))
        self.assertFalse(
            policy.reasons(
                assessed(dilirank=[{"concern": "vMost-DILI-concern"}]), "standard"
            )
        )

    def test_route_and_missing_data(self):
        self.assertEqual(assessed(tox={"ames": [0]})["assessment"]["grade"], "A")
        self.assertEqual(
            assessed("dermal", tox={"ames": [0]})["assessment"]["grade"], "U"
        )
        for key in policy.SKIN:
            self.assertFalse(policy.reasons(assessed(tox={key: [1]}), "standard"))
            self.assertTrue(
                policy.reasons(assessed("dermal", tox={key: [1]}), "standard")
            )
        conflict = assessed("dermal", tox={"hppt": [0], "skin_reaction": [1]})
        self.assertTrue(conflict["assessment"]["review"])
        self.assertFalse(conflict["assessment"]["exclude"])
        for pred in (
            prediction(domain=False, high=True),
            prediction(supports_priority=False),
        ):
            row = assessed(predictions={"ames": pred})
            self.assertEqual(row["assessment"]["grade"], "U")
            self.assertFalse(policy.reasons(row, "standard"))
            self.assertTrue(policy.reasons(row, "strict"))

    def test_prediction_quorum_and_secondary_signals(self):
        for pred, grade in [
            (prediction(), "B"),
            (prediction(rf=0.98, warning=True), "C"),
            (prediction(rf=0.91, hgb=0.9, warning=True, high=True), "D"),
        ]:
            row = assessed(predictions={"ames": pred})
            self.assertEqual(row["assessment"]["grade"], grade)
            self.assertFalse(policy.reasons(row, "loose"))
            self.assertEqual(bool(policy.reasons(row, "standard")), grade == "D")
            self.assertEqual(bool(policy.reasons(row, "strict")), grade != "B")
            self.assertFalse(
                policy.reasons(assessed(predictions={"cyp3a4_veith": pred}), "standard")
            )

    def test_current_limits_and_archived_limits(self):
        r = assessed(logS=-7, ro5=2, interference=["test"])
        self.assertFalse(catalog.profile_reasons(r, "drug", "standard"))
        self.assertTrue(catalog.profile_reasons(r, "drug", "standard", 3))
        self.assertEqual(len(r["assessment"]["notes"]), 3)
        self.assertTrue(policy.reasons(assessed(logS=-7.01), "standard"))
        self.assertTrue(policy.reasons(assessed(ro5=3), "standard"))
        self.assertFalse(policy.reasons(assessed("dermal", ro5=3), "standard"))

    def test_deterministic_prefix_and_shortages(self):
        rows = [
            dict(id=i, assessment={"grade": grade})
            for i, grade in enumerate("A" * 4000 + "C" * 750 + "U" * 250)
        ]
        order = list(policy.ordered(rows, list))
        self.assertEqual(order, list(policy.ordered(rows, list)))
        self.assertEqual(
            Counter(r["assessment"]["grade"] for r in order[:500]),
            {"A": 400, "C": 75, "U": 25},
        )
        self.assertEqual(len(set(r["id"] for r in order)), 5000)
        self.assertEqual(len(list(policy.ordered(rows[:17], list))), 17)

    def test_result_rank_never_reorders_vina_or_mixes_pockets(self):
        rows = [
            dict(
                cid=str(i),
                tier="matched",
                tier_rank=i + 1,
                energy=i - 9,
                result_structure="x",
                result_pocket=pocket,
                assessment={"grade": grade, "notes": []},
            )
            for i, (grade, pocket) in enumerate(
                [("C", 1), ("A", 1), ("U", 2), ("B", 1)]
            )
        ]
        rows[-1].update(tier_rank=None, tier="quarantined")
        runs.toxicity_ranks(rows)
        self.assertEqual([r.get("tox_rank") for r in rows], [2, 1, 1, None])
        self.assertEqual([r["energy"] for r in rows], [-9, -8, -7, -6])


class ModelTests(TestCase):
    def test_label_normalization_clashes_and_scaffold_split(self):
        labels, dropped = toxicity.normalize(
            [("CCO", 1), ("OCC", 0), ("CC.CC", 0)], catalog.parent
        )
        self.assertEqual(labels, {"CCO": {0, 1}})
        self.assertEqual(dropped, 1)
        groups = np.repeat(np.arange(50), 4)
        labels = np.tile([0, 1], 100)
        parts = qsar.split(groups, labels)
        self.assertEqual(sorted(np.concatenate(parts)), list(range(200)))
        self.assertEqual(sum(len(set(groups[i])) for i in parts), 50)

    def test_hold_requires_both_models_and_validation(self):
        y = np.array([0, 1] * 60)
        scores = np.column_stack([y, y]).astype(float)
        self.assertTrue(qsar.evaluate(y, scores, np.ones(120), 0.4)["can_hold"])
        self.assertFalse(qsar.evaluate(y, scores, np.zeros(120), 0.4)["can_hold"])
        scores[:10] = 1
        self.assertFalse(qsar.evaluate(y, scores, np.ones(120), 0.4)["can_hold"])
        scores[:, 1] = 0.5
        self.assertEqual(qsar.evaluate(y, scores, np.ones(120), 0.4)["hold"]["tp"], 0)


class PanelTests(TestCase):
    def setUp(self):
        router = Mock()
        self.queue = Mock()
        api.register(router, self.queue, None)
        self.api = {
            r.name: r.endpoint for r in router.include_router.call_args.args[0].routes
        }
        rows = [
            example("a", tox={"ames": [0]}),
            example("b", tox={"skin_reaction": [1]}),
            example(
                "c",
                predictions={
                    "ames": prediction(rf=0.97, hgb=0.95, warning=True, high=True)
                },
            ),
        ]
        panels = policy.freeze(rows, ["drug"], catalog.PROFILES, catalog.curated_order)
        self.data = dict(
            filter_version=4, rows=rows, panels=panels, procurement="individual-sku-v1"
        )
        self.enterContext(patch.object(catalog, "snapshot", return_value=self.data))
        self.enterContext(patch.object(api, "require_skus", return_value=self.data))
        self.enterContext(patch.object(api, "annotation", return_value={}))
        self.enterContext(patch.object(runs, "quarantine", return_value={}))
        catalog.panel.cache_clear()
        self.addCleanup(catalog.panel.cache_clear)
        self.params = dict(
            category="drug", profile="standard", version="b" * 16, size=6814
        )

    def test_panel_preview_and_workbook_follow_frozen_route(self):
        preview = self.api["preview"]
        options = dict(self.params, limit=25, offset=0, route="dermal")
        result = preview(**options)
        self.assertEqual(result["panel"], 1)
        self.assertEqual(result["panel_grades"], {"U": 1})
        self.assertEqual(runs.members(options)[0]["id"], "a")
        self.assertEqual(len(runs.members(self.params)), 2)
        kwargs = dict(options, excluded=True, held=True, grade="D")
        self.assertEqual(preview(**kwargs)["items"][0]["id"], "c")
        book = load_workbook(BytesIO(preview(**kwargs, export="xlsx").body))
        headers, row = list(book.worksheets[0].values)
        values = dict(zip(headers, row, strict=True))
        self.assertEqual(values["독성 등급"], "D")
        self.assertEqual(values["판정"], "보류")
        self.assertIn("0.970", values["Ames · RF / HGB / 유사도 / 상태"])
        self.assertEqual(values["재고 상태"], "재확인 필요")

    def test_expired_stock_does_not_mutate_history(self):
        request = api.Batch(
            **self.params,
            budget=500,
            strategy="full",
            accession="P12345",
            request_id=uuid4(),
        )
        with self.assertRaises(HTTPException) as error:
            self.api["estimate"](request)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(len(runs.members(self.params)), 2)

    def test_retention_counts_only_prediction_holds(self):
        stats = policy.audit(self.data["rows"], self.data["panels"])[
            "drug/standard/systemic"
        ]
        self.assertEqual(stats["prediction_only_holds"], 1)
        self.assertAlmostEqual(stats["retention"], 2 / 3)
        self.assertFalse(stats["retention_target_met"])
