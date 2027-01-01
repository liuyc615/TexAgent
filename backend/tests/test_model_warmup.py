import unittest
from threading import Event
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.health import router
from app.core.config import Settings
from app.db.session import get_db
from app.main import lifespan
from app.services import model_warmup as probes


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Settings(_env_file=None, embedding_mode="local", reranker_mode="local",
                            embedding_endpoint="", retrieval_mode="auto", eval_embedded=False)
        self.app = FastAPI(lifespan=lifespan)
        self.app.include_router(router)
        self.db = Mock()
        self.app.dependency_overrides[get_db] = lambda: self.db
        self.enterContext(patch("app.main.settings", self.cfg))
        self.encode = self.enterContext(patch.object(probes.embeddings, "encode_texts", return_value=[[1.] * 512]))
        self.load = self.enterContext(patch.object(probes.knowledge_reranker, "_load"))
        self.rank = self.enterContext(patch.object(probes.knowledge_reranker, "rerank",
                                                   return_value=Mock(scores={"a": .9, "b": .1})))

    def test_probes_once_and_serve_health_during_startup(self):
        started, release, done = Event(), Event(), Event()
        original = probes.warmup

        def blocked(settings, state):
            started.set()
            release.wait(5)
            original(settings, state)
            done.set()

        with patch("app.main.warmup", blocked), TestClient(self.app) as client:
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(client.get("/health/live").status_code, 200)
                pending = client.get("/health/ready")
                self.assertEqual(pending.status_code, 503)
                self.assertEqual(pending.json()["embedding"], "warming")
            finally:
                release.set()
            self.assertTrue(done.wait(2))
            for _ in range(2):
                response = client.get("/health/ready")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": "ready", "database": "available",
                                                   "embedding": "ready", "reranker": "ready"})
            self.db.execute.side_effect = RuntimeError()
            self.assertEqual(client.get("/health/ready").status_code, 503)
        self.encode.assert_called_once()
        self.load.assert_called_once_with(self.cfg.reranker_model_path or "", self.cfg.reranker_threads)
        self.rank.assert_called_once()

    def test_failed_encoder_and_inference_are_not_ready(self):
        self.encode.return_value = None
        self.rank.side_effect = RuntimeError("private diagnostic")
        done = Event()

        def run(settings, state):
            probes.warmup(settings, state)
            done.set()

        self.enterContext(patch("app.main.warmup", run))
        with self.assertLogs(probes.logger, "ERROR"), TestClient(self.app) as client:
            self.assertTrue(done.wait(2))
            self.assertEqual(client.get("/health/live").status_code, 200)
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private diagnostic", response.text)
        self.assertEqual(self.app.state.retrieval_models, {"embedding": "failed", "reranker": "failed"})

    def test_skip_unconfigured_paths_and_remote_embeddings(self):
        for overrides in ({"embedding_mode": "mock"}, {"retrieval_mode": "keyword"},
                          {"embedding_endpoint": "https://example.invalid", "reranker_mode": "off"}):
            state = probes.initial_state(self.cfg.model_copy(update=overrides))
            probes.warmup(self.cfg.model_copy(update=overrides), state)
            self.assertEqual(state, {"embedding": "skipped", "reranker": "skipped"})
        self.encode.assert_not_called()
        self.rank.assert_not_called()
        self.load.assert_not_called()

    def test_vector_only_does_not_load_ranker(self):
        self.cfg.retrieval_mode = "vector"
        state = probes.initial_state(self.cfg)
        probes.warmup(self.cfg, state)
        self.assertEqual(state, {"embedding": "ready", "reranker": "skipped"})
        self.load.assert_not_called()
