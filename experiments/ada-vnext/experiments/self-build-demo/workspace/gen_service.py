with open('service.py', 'w', encoding='utf-8') as f:
    f.write('''from models import TaskItem
from storage import TaskStore

class TaskTrackerService:
    def __init__(self, store=None):
        self.store = store or TaskStore()

    def create_task(self, title: str) -> TaskItem:
        item = TaskItem(title=title)
        self.store.save_task(item)
        return item

    def complete_task(self, task_id: str) -> bool:
        item = self.store.get_task(task_id)
        if not item: return False
        item.status = "COMPLETED"
        self.store.save_task(item)
        return True
''')
