"""Regression tests for retried submissions and cancellation while queued."""

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

import app


class SubmissionTests(TestCase):
    def test_concurrent_retries_and_cancellation(self):
        request = app.Run(
            request_id=uuid4(),
            accession="P00533",
            mode="auto",
            format="smiles",
            ligand="CCO",
        )
        queue = Mock()
        queue.submit.side_effect = lambda *args: Future()
        with (
            TemporaryDirectory() as tmp,
            patch.multiple(
                app, JOBS=Path(tmp), queue=queue, slots=BoundedSemaphore(1), pending={}
            ),
            patch.object(app, "coverage", return_value={"pockets": 1}),
            ThreadPoolExecutor(max_workers=4) as clients,
        ):
            ids = list(clients.map(lambda _: app.submit(request)["id"], range(8)))
            self.assertEqual(set(ids), {request.request_id.hex})
            queue.submit.assert_called_once()
            conflict = request.model_copy(update={"ligand": "CCC"})
            with self.assertRaises(HTTPException) as error:
                app.submit(conflict)
            self.assertEqual(error.exception.status_code, 409)

            other = request.model_copy(update={"request_id": uuid4()})
            with self.assertRaises(HTTPException) as error:
                app.submit(other)
            self.assertEqual(error.exception.status_code, 429)
            app.cancel(request.request_id)
            app.cancel(request.request_id)
            self.assertEqual(app.status(request.request_id)["status"], "cancelled")
            self.assertEqual(app.submit(request)["id"], ids[0])
            queue.submit.assert_called_once()
            self.assertEqual(app.submit(other)["id"], other.request_id.hex)
            app.cancel(other.request_id)

    def test_preparation_failure_can_retry_without_an_orphaned_job(self):
        req = app.Run(
            request_id=uuid4(),
            accession="P00533",
            mode="auto",
            format="smiles",
            ligand="CCO",
        )
        queue = Mock()
        queue.submit.side_effect = RuntimeError("worker pool unavailable")
        with (
            TemporaryDirectory() as tmp,
            patch.multiple(
                app, JOBS=Path(tmp), queue=queue, slots=BoundedSemaphore(1), pending={}
            ),
            patch.object(app, "coverage", return_value={"pockets": 1}),
        ):
            with (
                patch.object(app, "state", side_effect=OSError("disk full")),
                self.assertRaises(HTTPException) as error,
            ):
                app.submit(req)
            self.assertEqual(error.exception.status_code, 507)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            job = app.submit(req)
            self.assertEqual(app.status(req.request_id)["status"], "failed")
            self.assertEqual(app.submit(req), job)
            queue.submit.assert_called_once()
