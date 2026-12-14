import os
import tempfile
import unittest

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.NamedTemporaryFile(delete=False)
        self.temp.close()
        os.environ["DATABASE_PATH"] = self.temp.name
        from web_app import storage
        self.storage = storage
        self.storage.DB_PATH = self.temp.name
        self.storage.init_db()

    def tearDown(self):
        os.unlink(self.temp.name)

    def test_register_login_and_session(self):
        self.storage.register("student01", "safe-password-123")
        token = self.storage.login("student01", "safe-password-123")
        self.assertIsNotNone(token)
        self.assertIsInstance(self.storage.user_for_token(token), int)
        self.assertIsNone(self.storage.login("student01", "wrong-password"))

if __name__ == "__main__":
    unittest.main()
