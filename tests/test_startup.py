import os
import tempfile
import unittest
from contextlib import closing
from getpass import GetPassWarning
from pathlib import Path
from unittest.mock import patch

from learning_pilot.__main__ import LearningAgent, LearningServer, model_config
from learning_pilot.store import CourseStore


class StartupTests(unittest.TestCase):
    def test_launcher_key_is_requested_only_when_needed_and_stays_in_memory(self):
        with tempfile.TemporaryDirectory() as folder, patch('learning_pilot.__main__.ROOT', Path(folder)), \
                patch.dict(os.environ, {}, clear=True), patch('learning_pilot.__main__.sys.stdin.isatty', return_value=True), \
                patch('learning_pilot.__main__.getpass', return_value='test-key') as read_key:
            self.assertEqual(model_config(prompt=True).api_key, 'test-key')
            read_key.assert_called_once()
            self.assertNotIn('OPENAI_API_KEY', os.environ)
            self.assertFalse((Path(folder) / '.env').exists())
            read_key.reset_mock()
            os.environ['OPENAI_API_KEY'] = 'configured-key'
            self.assertEqual(model_config(prompt=True).api_key, 'configured-key')
            os.environ['LEARNING_PILOT_DISABLE_AI'] = '1'
            self.assertIsNone(model_config(prompt=True))
            read_key.assert_not_called()

    def test_launcher_can_continue_without_a_key(self):
        with tempfile.TemporaryDirectory() as folder, patch('learning_pilot.__main__.ROOT', Path(folder)), \
                patch.dict(os.environ, {}, clear=True), patch('learning_pilot.__main__.sys.stdin.isatty', return_value=True), \
                patch('learning_pilot.__main__.getpass', side_effect=['', GetPassWarning]), patch('builtins.print'):
            self.assertIsNone(model_config(prompt=True))
            self.assertIsNone(model_config(prompt=True))

    def test_server_initializes_both_databases_before_serving_requests(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'runtime' / 'learning-pilot.sqlite3'
            store = CourseStore(path)
            with LearningServer(('127.0.0.1', 0), store, LearningAgent()) as server:
                with closing(store.connect()) as conn:
                    self.assertIsNotNone(conn.execute("SELECT name FROM sqlite_master WHERE name = 'courses'").fetchone())
                self.assertTrue(path.with_name('learning-pilot-workflow.sqlite3').is_file())
                self.assertIsNotNone(server.workflow_db.execute("SELECT name FROM sqlite_master WHERE name = 'checkpoints'").fetchone())
