with open('models.py', 'w', encoding='utf-8') as f:
    f.write('''import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

@dataclass
class TaskItem:
    task_id: str = field(default_factory=lambda: f"item_{uuid.uuid4().hex[:8]}")
    title: str = ""
    status: str = "PENDING"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self):
        return {"task_id": self.task_id, "title": self.title, "status": self.status, "created_at": self.created_at}
''')
