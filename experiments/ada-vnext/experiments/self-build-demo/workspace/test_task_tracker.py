import unittest
from service import TaskTrackerService

class TestTaskTracker(unittest.TestCase):
    def setUp(self):
        self.service = TaskTrackerService()

    def test_create_and_complete_task(self):
        item = self.service.create_task('Test autonomous build')
        self.assertEqual(item.title, 'Test autonomous build')
        self.assertEqual(item.status, 'PENDING')
        ok = self.service.complete_task(item.task_id)
        self.assertTrue(ok)
        updated = self.service.store.get_task(item.task_id)
        self.assertEqual(updated.status, 'COMPLETED')

if __name__ == '__main__':
    unittest.main()
