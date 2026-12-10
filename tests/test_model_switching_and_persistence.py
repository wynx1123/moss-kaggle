import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import httpx

import model_cache
from model_cache import CacheError, ModelCache, resolve_hf_repo
from panel.studio import StudioError, validate_requirements, validate_settings


class ModelSwitchingAndPersistenceTests(unittest.TestCase):
    def test_persist_to_drive_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = ModelCache(root / 'cache')
            drive = root / 'drive'
            cache.configure({'drive_root': str(drive), 'min_free_bytes': 0})
            model_file = cache.root / 'qwen3-8b.gguf'
            payload = b'gguf-weights-data'
            model_file.write_bytes(payload)

            res = cache.persist_to_drive('qwen3-8b.gguf')
            self.assertTrue(res['ok'])
            self.assertTrue(res['persisted'])
            self.assertFalse(res['cached'])
            self.assertEqual((drive / 'qwen3-8b.gguf').read_bytes(), payload)

            # Second call detects existing size match
            res2 = cache.persist_to_drive('qwen3-8b.gguf')
            self.assertTrue(res2['cached'])

    def test_resolve_hf_repo_extracts_lfs_sha256(self):
        orig_https = model_cache.public_https
        orig_client = httpx.AsyncClient
        sha = 'a' * 64
        mock_json = {
            'siblings': [
                {'rfilename': 'Q4_K_M/qwen3-8b-q4_k_m.gguf', 'lfs': {'sha256': sha, 'size': 4096}},
                {'rfilename': 'README.md', 'size': 123},
            ]
        }
        try:
            model_cache.public_https = lambda url: None
            model_cache.httpx.AsyncClient = lambda **kw: orig_client(
                transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_json)), **kw
            )
            res = asyncio.run(resolve_hf_repo('Qwen/Qwen3-8B-GGUF'))
            self.assertTrue(res['ok'])
            self.assertEqual(len(res['files']), 1)
            self.assertEqual(res['files'][0]['filename'], 'Q4_K_M/qwen3-8b-q4_k_m.gguf')
            self.assertEqual(res['files'][0]['sha256'], sha)
            self.assertEqual(res['files'][0]['size'], 4096)
        finally:
            model_cache.public_https = orig_https
            model_cache.httpx.AsyncClient = orig_client

    def test_studio_allows_safe_subdir_gguf_and_blocks_traversal(self):
        ok = validate_settings({
            'llm': {
                'source': 'drive',
                'repo': 'Qwen/Qwen3-8B-GGUF',
                'filename': 'Q4_K_M/qwen3-8b-q4_k_m.gguf',
            }
        })
        self.assertEqual(ok['llm']['filename'], 'Q4_K_M/qwen3-8b-q4_k_m.gguf')
        self.assertEqual(ok['llm']['source'], 'drive')
        with self.assertRaises(StudioError):
            validate_settings({'llm': {'filename': '../escape.gguf'}})

    def test_route_requirements_accepts_preferred_models(self):
        req = validate_requirements({'mode': 'llm', 'needs_llm': True, 'preferred_models': ['qwen3-8b.gguf']})
        self.assertEqual(req['preferred_models'], ['qwen3-8b.gguf'])


if __name__ == '__main__':
    unittest.main()
