from unittest import TestCase

from plexio.sessions import _config_hash


class TestSessionsDeep(TestCase):
    def test_config_hash_non_serializable_does_not_crash(self):
        # Should not raise even if a value is not JSON-serializable.
        result = _config_hash({'a': object()})
        self.assertIsInstance(result, str)
        self.assertEqual(len(result), 64)

    def test_config_hash_stable(self):
        self.assertEqual(_config_hash({'a': 1, 'b': 2}), _config_hash({'b': 2, 'a': 1}))

    def test_config_hash_differs(self):
        self.assertNotEqual(_config_hash({'a': 1}), _config_hash({'a': 2}))
