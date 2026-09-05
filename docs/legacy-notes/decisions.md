# Decisiones de arquitectura de ADA

## 2026-09-03

### Modelo local como prioridad

ADA debe poder funcionar sin pagar por un modelo.

El modelo online es opcional.

### Ollama

Se utilizará Ollama como runtime inicial para modelos locales.

### Modelo inicial

Qwen3 8B.

### Arquitectura

ADA debe separar:

- Agente
- Modelos
- Memoria
- Herramientas
- Permisos

### Modelos

models/local.py:
Modelo local mediante Ollama.

models/online.py:
Modelo online opcional.

### Objetivo futuro

ADA deberá poder utilizar herramientas para:

- Leer archivos
- Crear archivos
- Modificar archivos
- Buscar código
- Ejecutar comandos
- Ejecutar pruebas
- Trabajar con Git
- Analizar Excel
- Trabajar con bases de datos
- Trabajar con imágenes
- Trabajar con modelos 3D
