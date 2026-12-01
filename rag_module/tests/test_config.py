"""Unit tests for RAG configuration."""

import os
import unittest
from unittest.mock import patch

from rag_module.config.settings import Settings, get_settings, reset_settings


class TestSettings(unittest.TestCase):
    def setUp(self) -> None:
        reset_settings()

    def tearDown(self) -> None:
        reset_settings()

    def test_default_settings(self) -> None:
        cfg = Settings()
        self.assertEqual(cfg.backend_base_url, "http://127.0.0.1:8000/api")
        self.assertEqual(cfg.default_segmentation_method, "clause_aware")
        self.assertEqual(cfg.default_retrieval_strategy, "hybrid")
        self.assertEqual(cfg.retrieval_top_k, 5)
        self.assertEqual(cfg.rrf_k, 60)
        self.assertEqual(cfg.embedding_tier, "tier1")
        self.assertEqual(cfg.embedding_model_name, "intfloat/multilingual-e5-small")
        # "none", not "mock". The mock provider returns scripted text, so a
        # deployment that simply forgot to configure a model would have put
        # invented sentences in front of a user. The default must be a
        # provider that cannot answer, so the pipeline falls back to the
        # labelled extractive path instead.
        self.assertEqual(cfg.llm_provider, "none")
        self.assertEqual(cfg.llm_model_name, "")
        self.assertIsNone(cfg.llm_api_key)
        # Generation defaults that the Ask service reads.
        self.assertEqual(cfg.llm_timeout_seconds, 60.0)
        self.assertEqual(cfg.context_char_budget, 12000)
        self.assertEqual(cfg.candidate_depth, 20)
        self.assertTrue(cfg.enable_dense)

    @patch.dict(
        os.environ,
        {
            "BODHSETU_RAG_BACKEND_URL": "http://custom-host:9000/api/",
            "BODHSETU_RAG_TOP_K": "10",
            "BODHSETU_RAG_EMBEDDING_TIER": "tier2",
            "BODHSETU_RAG_LLM_PROVIDER": "ollama",
        },
    )
    def test_environment_variable_overrides(self) -> None:
        cfg = Settings.from_env()
        self.assertEqual(cfg.backend_base_url, "http://custom-host:9000/api")
        self.assertEqual(cfg.retrieval_top_k, 10)
        self.assertEqual(cfg.embedding_tier, "tier2")
        self.assertEqual(cfg.embedding_model_name, "BAAI/bge-m3")
        self.assertEqual(cfg.llm_provider, "ollama")

    def test_get_settings_caches_instance(self) -> None:
        s1 = get_settings()
        s2 = get_settings()
        self.assertIs(s1, s2)


if __name__ == "__main__":
    unittest.main()

