readme = """# Task REST API Service (Built by ADA)

## Descripción
API REST ligera desarrollada en Python estándar (sin dependencias externas) para la gestión de tareas.
Soporta operaciones CRUD (Create, Read, Update, Delete) con validación de entradas y persistencia SQLite.

## Requisitos
- Python 3.10+ (Biblioteca estándar)

## Ejecución
Para iniciar el servidor HTTP REST API:
```bash
python task_api.py
```
El servidor se iniciará en `http://127.0.0.1:8088`.

## Endpoints
- `POST /tasks`: Crea una nueva tarea. Body JSON: `{"title": "Nombre", "description": "Detalles"}`
- `GET /tasks`: Lista todas las tareas.
- `GET /tasks/{id}`: Obtiene el detalle de una tarea.
- `PUT /tasks/{id}`: Actualiza título, descripción o estado de una tarea.
- `DELETE /tasks/{id}`: Elimina una tarea existente.

## Pruebas Automatizadas
Para ejecutar la suite completa de pruebas unitarias e integración:
```bash
python -m unittest test_task_api.py
```
"""

with open("README.md", "w", encoding="utf-8") as f:
    f.write(readme.strip())
print("Created README.md successfully")
