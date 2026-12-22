# .github

Configuración común para todos los repositorios de la organización.

| Qué | Dónde |
|---|---|
| Plantillas de issues (para todos los repos sin plantillas propias) | `.github/ISSUE_TEMPLATE/` |
| Labels comunes | `config/labels.yml` |
| Tipos de issue de la organización | `config/issue-types.yml` |
| Sincronización automática | `.github/workflows/sync-labels.yml` + `scripts/sync_org_metadata.py` |
| Dependabot en todos los repos (Evergreen) | `.github/workflows/evergreen.yml` + `config/dependabot-extra.yml` |

## Cómo funciona

- **Plantillas**: GitHub las usa en cualquier repo que **no** tenga carpeta `.github/ISSUE_TEMPLATE` propia. Si un repo tiene aunque sea un archivo ahí, pierde todas las de la organización. Este repo tiene que ser **público**.
- **Proyecto**: todas las plantillas añaden la issue al proyecto de organización [🗓️ Sprints Foundation 29](https://github.com/orgs/foundation29org/projects/1) (`projects:`). Hace falta permiso de escritura en el proyecto (los miembros de la organización lo tienen).
- **Labels**: el workflow las crea o actualiza en todos los repos activos (sin archivados ni forks). Si un repo tiene una label antigua que aparece en `aliases` (por ejemplo `bug`), la **renombra**, así los issues y PRs la conservan.
- Se ejecuta al cambiar `config/`, cada día (recupera las labels borradas y cubre los repos nuevos) y a mano desde *Actions*.
- A mano, por defecto es **dry run**. `prune` borra las labels que no están en `labels.yml`: úsalo solo cuando todo esté revisado.

## Puesta en marcha

1. Crear una **GitHub App** de la organización (sin webhook) con permisos:
   - Repository → **Issues: Read and write** · **Metadata: Read** (labels)
   - Repository → **Contents**, **Pull requests** y **Workflows: Read and write** (Evergreen)
   - Organization → **Issue types: Read and write**

   Cada workflow pide a la app solo los permisos que necesita.
2. Instalarla en la organización, en **todos los repositorios**.
3. En este repo: variable `SYNC_APP_ID` (ID de la app) y secreto `SYNC_APP_PRIVATE_KEY` (clave privada `.pem`).
4. Lanzar el workflow a mano con *dry run*, revisar el resumen y después lanzarlo de verdad.

## Evergreen (Dependabot)

- Abre una PR con `.github/dependabot.yml` en cada repo que no lo tenga, o lo completa con los ecosistemas que falten.
- Actualizaciones semanales (lunes), agrupadas, con la label `📦 dependencies` y un *cooldown* de unos días (`config/dependabot-extra.yml`).
- Las actualizaciones de seguridad no se activan aquí: van en la configuración de seguridad de la organización.
- A mano, por defecto es **dry run** (solo lista). Programado: el día 1 de cada mes, creando PRs. No duplica PRs ya abiertas.
- Repos a excluir: variable `EVERGREEN_EXEMPT_REPOS` (`org/repo1,org/repo2`).
- Foto rápida desde tu máquina, sin crear nada: `./scripts/evergreen-dry-run.sh <organizacion>` (necesita `gh` y `uv`).

## Pruebas en local

```bash
export GH_PAGER=cat
pip install pyyaml
ORG=<organizacion> GH_TOKEN=$(gh auth token) DRY_RUN=true python3 scripts/sync_org_metadata.py labels
```

## Notas

- **Dependabot** usa la label `dependencies`. Para que use la nueva, en cada `dependabot.yml`: `labels: ["📦 dependencies"]`.
- Gestionar labels requiere permiso de escritura en el repo. No se pueden bloquear; la sincronización diaria las vuelve a crear si alguien las borra.

## Reglas de la rama principal

`config/rulesets/default-branch-pr.json` define un ruleset de organización para la rama principal de todos los repos:

- Todo cambio entra por pull request (no hace falta aprobación, pero sí la PR, así que el CI se ejecuta antes de llegar a main).
- No se puede hacer force push ni borrar la rama.
- Los administradores de la organización pueden saltarse la regla **solo dentro de una PR** (por ejemplo, para hacer merge sin esperar), nunca con un push directo.

Para aplicarlo o actualizarlo: `./scripts/apply-org-rulesets.sh` (con `DRY_RUN=true` solo muestra lo que haría). Se ve en *Settings → Repository → Rulesets* de la organización.

