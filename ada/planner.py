"""
Planner Model for ADA (Phase 11.3).

Transforms high-level user objectives into structured Plans composed of
Tasks, Task Priorities, Component Ownerships, and DAG Task Dependencies.

Purely logical planning layer: does NOT execute tasks or interact with OS processes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple, Union

if TYPE_CHECKING:
    from ada.project import Project
    from ada.task import Task


class PlanStatus(Enum):
    """Lifecycle states for an ADA Plan."""
    DRAFT = "DRAFT"
    READY = "READY"
    INVALID = "INVALID"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"

    @classmethod
    def from_str(cls, value: Union[str, PlanStatus]) -> PlanStatus:
        """Parses a string or enum into a valid PlanStatus."""
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"PlanStatus must be a string or PlanStatus enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [s.value for s in cls]
            raise ValueError(f"Invalid PlanStatus: '{value}'. Allowed statuses: {allowed}") from None


@dataclass(frozen=True)
class PlanStep:
    """Read-only summary of an individual step within a Plan."""
    step_index: int
    title: str
    description: str
    task_id: str
    priority: str
    component_id: Optional[str] = None
    dependencies: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the PlanStep to a dictionary."""
        return {
            "step_index": self.step_index,
            "title": self.title,
            "description": self.description,
            "task_id": self.task_id,
            "priority": self.priority,
            "component_id": self.component_id,
            "dependencies": list(self.dependencies),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PlanStep:
        """Deserializes a PlanStep from a dictionary."""
        return cls(
            step_index=data["step_index"],
            title=data["title"],
            description=data.get("description", ""),
            task_id=data["task_id"],
            priority=data.get("priority", "NORMAL"),
            component_id=data.get("component_id"),
            dependencies=tuple(data.get("dependencies", [])),
        )


class Plan:
    """
    Structured Plan aggregate representing a decomposed objective into a DAG of Tasks.
    """

    def __init__(
        self,
        plan_id: str,
        project_id: str,
        objective: str,
        task_ids: Union[List[str], Tuple[str, ...], Set[str]],
        status: Union[str, PlanStatus] = PlanStatus.READY,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not plan_id or not isinstance(plan_id, str) or not plan_id.strip():
            raise ValueError("plan_id must be a non-empty string")
        if not project_id or not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id must be a non-empty string")
        if not objective or not isinstance(objective, str) or not objective.strip():
            raise ValueError("objective must be a non-empty string")
        if task_ids is None or len(task_ids) == 0:
            raise ValueError("Plan must contain at least one task ID")

        # Deduplicate task_ids while preserving order
        unique_tasks: List[str] = []
        for tid in task_ids:
            if not isinstance(tid, str) or not tid.strip():
                raise ValueError("All task_ids must be non-empty strings")
            clean_tid = tid.strip()
            if clean_tid not in unique_tasks:
                unique_tasks.append(clean_tid)

        if not unique_tasks:
            raise ValueError("Plan must contain at least one task ID")

        now = datetime.now(timezone.utc).isoformat()
        self._plan_id = plan_id.strip()
        self._project_id = project_id.strip()
        self._objective = objective.strip()
        self._task_ids: Tuple[str, ...] = tuple(unique_tasks)
        self._status = PlanStatus.from_str(status)
        self._created_at = created_at or now
        self._updated_at = updated_at or now
        self._metadata = dict(metadata or {})

    @property
    def plan_id(self) -> str:
        return self._plan_id

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def objective(self) -> str:
        return self._objective

    @property
    def task_ids(self) -> Tuple[str, ...]:
        return self._task_ids

    @property
    def status(self) -> PlanStatus:
        return self._status

    @property
    def created_at(self) -> str:
        return self._created_at

    @property
    def updated_at(self) -> str:
        return self._updated_at

    @property
    def metadata(self) -> Dict[str, Any]:
        return dict(self._metadata)

    def _touch(self) -> None:
        self._updated_at = datetime.now(timezone.utc).isoformat()

    def set_status(self, new_status: Union[str, PlanStatus]) -> None:
        """Updates the plan status."""
        target = PlanStatus.from_str(new_status)
        if self._status != target:
            self._status = target
            self._touch()

    def validate(self, project: Project) -> None:
        """
        Validates that:
        1. plan.project_id matches project.project_id
        2. All task_ids exist within project.tasks
        3. No external task dependencies exist
        4. DAG contains no cycles
        """
        if self._project_id != project.project_id:
            raise ValueError(
                f"Plan project_id '{self._project_id}' does not match Project '{project.project_id}'"
            )

        project_tasks = {t.task_id: t for t in project.tasks}
        for tid in self._task_ids:
            if tid not in project_tasks:
                raise ValueError(f"Task '{tid}' referenced in Plan does not exist in Project '{project.project_id}'")

        # Validate dependencies exist within Plan tasks
        for tid in self._task_ids:
            task = project_tasks[tid]
            for dep_id in task.dependencies:
                if dep_id not in project_tasks:
                    raise ValueError(f"Task '{tid}' has external dependency '{dep_id}' not in Project")
                if dep_id not in self._task_ids:
                    raise ValueError(f"Task '{tid}' has dependency '{dep_id}' outside Plan tasks")

        # Topological sort validation (raises ValueError if cycle exists)
        self.get_execution_order(project)

    def get_execution_order(self, project: Project) -> List[str]:
        """
        Computes a topological sort of the task IDs in this plan using Kahn's algorithm.
        Returns a list of task IDs in linear execution order.
        Raises ValueError if a cycle is detected.
        """
        if self._project_id != project.project_id:
            raise ValueError(
                f"Plan project_id '{self._project_id}' does not match Project '{project.project_id}'"
            )

        plan_task_set = set(self._task_ids)
        project_tasks = {t.task_id: t for t in project.tasks}

        for tid in self._task_ids:
            if tid not in project_tasks:
                raise ValueError(f"Task '{tid}' in Plan is missing from Project '{project.project_id}'")

        in_degree: Dict[str, int] = {tid: 0 for tid in self._task_ids}
        graph: Dict[str, List[str]] = {tid: [] for tid in self._task_ids}

        for tid in self._task_ids:
            task = project_tasks[tid]
            for dep_id in task.dependencies:
                if dep_id in plan_task_set:
                    in_degree[tid] += 1
                    graph[dep_id].append(tid)

        queue = [tid for tid in self._task_ids if in_degree[tid] == 0]
        execution_order: List[str] = []

        while queue:
            curr = queue.pop(0)
            execution_order.append(curr)

            for successor in graph[curr]:
                in_degree[successor] -= 1
                if in_degree[successor] == 0:
                    queue.append(successor)

        if len(execution_order) != len(self._task_ids):
            raise ValueError("Cycle detected in plan DAG: cannot determine linear execution order")

        return execution_order

    def get_steps(self, project: Project) -> List[PlanStep]:
        """
        Returns a structured list of PlanStep objects in execution order.
        """
        order = self.get_execution_order(project)
        project_tasks = {t.task_id: t for t in project.tasks}

        steps: List[PlanStep] = []
        for idx, tid in enumerate(order, 1):
            task = project_tasks[tid]
            steps.append(
                PlanStep(
                    step_index=idx,
                    title=task.title,
                    description=task.description,
                    task_id=task.task_id,
                    priority=task.priority.value,
                    component_id=task.component_id,
                    dependencies=task.dependencies,
                )
            )
        return steps

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the Plan instance to a JSON-compatible dictionary."""
        return {
            "plan_id": self._plan_id,
            "project_id": self._project_id,
            "objective": self._objective,
            "task_ids": list(self._task_ids),
            "status": self._status.value,
            "created_at": self._created_at,
            "updated_at": self._updated_at,
            "metadata": dict(self._metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Plan:
        """Deserializes a Plan instance from a dictionary."""
        if not isinstance(data, dict):
            raise TypeError("Plan data must be a dictionary")

        return cls(
            plan_id=data["plan_id"],
            project_id=data["project_id"],
            objective=data["objective"],
            task_ids=data["task_ids"],
            status=PlanStatus.from_str(data.get("status", PlanStatus.READY)),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            metadata=dict(data.get("metadata", {})),
        )

    @classmethod
    def create(
        cls,
        project_id: str,
        objective: str,
        task_ids: Union[List[str], Tuple[str, ...]],
        plan_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Plan:
        """Factory method to create a new Plan."""
        p_id = plan_id or f"plan_{uuid.uuid4().hex[:12]}"
        return cls(
            plan_id=p_id,
            project_id=project_id,
            objective=objective,
            task_ids=task_ids,
            status=PlanStatus.READY,
            metadata=metadata,
        )


class Planner:
    """
    Deterministic Planning Engine for ADA.
    Decomposes high-level objectives into structured plans of tasks.
    """

    def create_plan(
        self,
        project: Project,
        objective: str,
        **kwargs: Any,
    ) -> Plan:
        """
        Generates a new Plan for the given project based on the objective.
        Creates tasks and dependencies within the project aggregate root.
        """
        if project is None:
            raise ValueError("Project must not be None")
        if not objective or not isinstance(objective, str) or not objective.strip():
            raise ValueError("Objective must be a non-empty string")

        clean_objective = objective.strip()
        task_specs = self._decompose_objective(project, clean_objective)

        created_tasks: List[Task] = []
        task_id_map: Dict[str, str] = {}  # spec_key -> task_id

        # Phase 1: Create tasks via project API
        for spec in task_specs:
            key = spec["key"]
            title = spec["title"]
            description = spec["description"]
            priority = spec["priority"]
            comp_id = spec.get("component_id")

            task = project.add_task(
                title=title,
                description=description,
                priority=priority,
                component_id=comp_id,
            )
            created_tasks.append(task)
            task_id_map[key] = task.task_id

        # Phase 2: Wire dependencies via project API
        for spec in task_specs:
            key = spec["key"]
            task_id = task_id_map[key]
            dep_keys = spec.get("depends_on_keys", [])
            for dep_key in dep_keys:
                if dep_key in task_id_map:
                    dep_task_id = task_id_map[dep_key]
                    project.add_task_dependency(task_id, dep_task_id)

        task_ids = [t.task_id for t in created_tasks]
        plan = Plan.create(
            project_id=project.project_id,
            objective=clean_objective,
            task_ids=task_ids,
            metadata={"strategy": "rule_based_decomposition", "task_count": len(task_ids)},
        )

        plan.validate(project)
        return plan

    def replan(
        self,
        project: Project,
        objective: str,
        **kwargs: Any,
    ) -> Plan:
        """
        Generates a new independent Plan for an updated objective.
        """
        return self.create_plan(project, objective, **kwargs)

    def _decompose_objective(self, project: Project, objective: str) -> List[Dict[str, Any]]:
        """
        Deterministic rule-based objective decomposition strategy.
        Maps objective keywords to structured task specs with component wiring.
        """
        from ada.task import TaskPriority

        comp_map = self._map_project_components(project)
        obj_lower = objective.lower()

        specs: List[Dict[str, Any]] = [
            {
                "key": "analysis",
                "title": f"Analizar requisitos: {objective}",
                "description": f"Definir alcance y especificaciones para {objective}",
                "priority": TaskPriority.HIGH,
                "component_id": None,
                "depends_on_keys": [],
            },
            {
                "key": "architecture",
                "title": "Diseñar arquitectura del sistema",
                "description": "Definir modelos de datos, módulos e interfaces",
                "priority": TaskPriority.HIGH,
                "component_id": comp_map.get("backend") or comp_map.get("infra"),
                "depends_on_keys": ["analysis"],
            },
        ]

        last_design_keys = ["architecture"]

        is_backend = any(
            w in obj_lower
            for w in [
                "backend",
                "api",
                "service",
                "web",
                "sistema",
                "plataforma",
                "aplicación",
                "database",
                "bd",
                "inventario",
            ]
        )
        if is_backend:
            specs.append({
                "key": "backend",
                "title": "Implementar lógica de backend y API",
                "description": "Desarrollar servicios core y endpoints",
                "priority": TaskPriority.HIGH,
                "component_id": comp_map.get("backend") or comp_map.get("database"),
                "depends_on_keys": list(last_design_keys),
            })
            last_design_keys = ["backend"]

        is_frontend = any(
            w in obj_lower
            for w in [
                "frontend",
                "ui",
                "interface",
                "web",
                "sistema",
                "plataforma",
                "aplicación",
                "pantalla",
                "inventario",
            ]
        )
        if is_frontend:
            specs.append({
                "key": "frontend",
                "title": "Implementar interfaz de usuario frontend",
                "description": "Desarrollar componentes visuales e interacción",
                "priority": TaskPriority.HIGH,
                "component_id": comp_map.get("frontend"),
                "depends_on_keys": ["architecture"],
            })
            if "backend" in [s["key"] for s in specs]:
                last_design_keys = ["backend", "frontend"]
            else:
                last_design_keys = ["frontend"]

        specs.append({
            "key": "integration",
            "title": "Integrar componentes del sistema",
            "description": "Conectar frontend, backend y servicios de datos",
            "priority": TaskPriority.NORMAL,
            "component_id": None,
            "depends_on_keys": list(last_design_keys),
        })

        specs.append({
            "key": "testing",
            "title": "Ejecutar pruebas y calidad",
            "description": "Validar pruebas unitarias, integración y requisitos",
            "priority": TaskPriority.NORMAL,
            "component_id": comp_map.get("tests"),
            "depends_on_keys": ["integration"],
        })

        specs.append({
            "key": "verification",
            "title": "Verificación final y documentación",
            "description": "Revisar entregables y documentar el proyecto",
            "priority": TaskPriority.LOW,
            "component_id": comp_map.get("docs"),
            "depends_on_keys": ["testing"],
        })

        return specs

    def _map_project_components(self, project: Project) -> Dict[str, str]:
        """
        Maps component categories to component_ids from project components.
        """
        from ada.project import ComponentType

        mapping: Dict[str, str] = {}
        for comp in project.components:
            cid = comp.component_id
            name_lower = comp.name.lower()
            ctype = comp.component_type

            if ctype == ComponentType.FRONTEND or "front" in name_lower or "ui" in name_lower or "web" in name_lower:
                mapping["frontend"] = cid
            elif ctype == ComponentType.BACKEND or "back" in name_lower or "api" in name_lower or "srv" in name_lower:
                mapping["backend"] = cid
            elif ctype == ComponentType.DATABASE or "db" in name_lower or "data" in name_lower or "base" in name_lower:
                mapping["database"] = cid
            elif ctype == ComponentType.INFRASTRUCTURE or "infra" in name_lower or "ops" in name_lower:
                mapping["infra"] = cid
            elif "test" in name_lower or "qa" in name_lower:
                mapping["tests"] = cid
            elif "doc" in name_lower:
                mapping["docs"] = cid

        return mapping
