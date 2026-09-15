
"""
Compatibility façade: canonical Project models are defined in ada.domain.project.
Re-exports canonical models for project import paths.
"""

from ada.domain.project import (
    Project,
    ProjectComponent,
    ProjectStatus,
    ComponentType,
)

__all__ = [
    "Project",
    "ProjectComponent",
    "ProjectStatus",
    "ComponentType",
]
