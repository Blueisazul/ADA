"""
ADA vNext — Planning Engine
Decomposes high-level objectives into structured plans with DAG tasks and component dependencies.
"""

from typing import Any, Dict, List, Optional
from ada_vnext.core.models import Project, Plan, TaskPriority, PlanStatus

class Planner:
    def create_plan(self, project: Project, objective: str, **kwargs: Any) -> Plan:
        if not project:
            raise ValueError("Project must not be None")
        if not objective or not isinstance(objective, str) or not objective.strip():
            raise ValueError("Objective must be a non-empty string")

        clean_obj = objective.strip()
        task_specs = self._decompose_objective(clean_obj)

        created_tasks = []
        task_id_map: Dict[str, str] = {}

        for spec in task_specs:
            key = spec["key"]
            task = project.add_task(
                title=spec["title"],
                description=spec["description"],
                priority=spec["priority"],
            )
            created_tasks.append(task)
            task_id_map[key] = task.task_id

        for spec in task_specs:
            key = spec["key"]
            t_id = task_id_map[key]
            for dep_key in spec.get("depends_on_keys", []):
                if dep_key in task_id_map:
                    project.add_task_dependency(t_id, task_id_map[dep_key])

        task_ids = [t.task_id for t in created_tasks]
        plan = Plan(
            plan_id=f"plan_{project.project_id}",
            project_id=project.project_id,
            objective=clean_obj,
            task_ids=task_ids,
            status=PlanStatus.READY,
        )
        plan.validate(project)
        return plan

    def _decompose_objective(self, objective: str) -> List[Dict[str, Any]]:
        specs = [
            {"key": "analysis", "title": f"Analizar requisitos: {objective}", "description": "Definir alcance y requisitos", "priority": TaskPriority.HIGH, "depends_on_keys": []},
            {"key": "architecture", "title": "Diseñar arquitectura del sistema", "description": "Definir modelo de datos e interfaces", "priority": TaskPriority.HIGH, "depends_on_keys": ["analysis"]},
            {"key": "backend", "title": "Implementar lógica backend y servicios", "description": "Desarrollar componentes core y rutas", "priority": TaskPriority.HIGH, "depends_on_keys": ["architecture"]},
            {"key": "testing", "title": "Implementar y ejecutar pruebas automatizadas", "description": "Validar casos unitarios e integración", "priority": TaskPriority.NORMAL, "depends_on_keys": ["backend"]},
            {"key": "verification", "title": "Verificación final y documentación", "description": "Verificar artefactos y documentar uso", "priority": TaskPriority.LOW, "depends_on_keys": ["testing"]},
        ]
        return specs
