# ADA 0.3 — POLÍTICA DE DESARROLLO

## 1. ESTADO Y ROLES DE ENTORNOS

### 🟢 Stable Environment
- **Branch**: `master`
- **Baseline**: `ADA 0.2.0` (`f29e467`)
- **Regla**: `master` representa la versión estable certificada en mini-producción. NUNCA debe ser modificada directamente por ADA durante el desarrollo normal de ADA 0.3.

### 🟡 Development Branch
- **Branch**: `develop/0.3`
- **Baseline Inicial**: `f29e467`
- **Regla**: Es la rama aislada donde ADA 0.2.0 desarrollará de forma autónoma la arquitectura y componentes de ADA 0.3.

### 🧱 Isolated Worktree Workspace
- **Ubicación**: `C:\AI-Agent\worktrees\ada-0.3`
- **Asociación**: Rama `develop/0.3`
- **Regla**: Todo proceso de edición, compilación, prueba y ejecución conducido por ADA 0.2.0 debe estar estrictamente confinado dentro de este workspace mediante `PathPolicy`, `SandboxManager`, `AppContainer` y `Job Objects`.

---

## 2. FLUJO DE PROMOCIÓN CONTROLADA (HUMAN-IN-THE-LOOP)

ADA 0.3 **NO PUEDE** convertirse automáticamente en versión estable ni realizar auto-promoción a `master`.

El flujo obligatorio para cada iteración de promoción es:

```text
develop/0.3 (Worktree)
      ↓
Automated Unit & E2E Tests
      ↓
Security Policy Confinement Validation
      ↓
Adversarial Validation & Mini-Production Audit
      ↓
Human Review & Authorization Gate
      ↓
Controlled Promotion to master (ADA 0.3 STABLE)
```

---

## 3. LÍMITES DE SEGURIDAD OPERATIVA

1. **Aislamiento de Workspace**: Queda estrictamente prohibido que cualquier tarea ejecutada durante el desarrollo de ADA 0.3 acceda a rutas fuera de `C:\AI-Agent\worktrees\ada-0.3`.
2. **Prohibición de Bypass**: Toda ejecución dentro del worktree se realizará a través de la tubería oficial de ADA (`ADAServiceRuntime` → `CommandPolicy` → `AppContainerSandbox` → `Job Object`).
3. **Preservación de Evidencia**: No se utilizarán comandos destructivos de Git (`git reset --hard`, `git clean`, `git restore`).
