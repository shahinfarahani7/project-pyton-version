# Language Policy

Package control documents, contracts, schemas, Cursor prompts, production gates, and English documentation stay English-only. The production-package validator rejects Persian/Arabic-script characters outside the allowlisted paths below.

Allowed Persian (or other RTL) content:

- Explicit locale docs: `*.fa.md`, `*.fa.html`
- Application and shared product resources: `src/apps/**`, `src/shared/**` (including `i18n` and `labelFa`)
- Business locale packs: `docs/business/**`, `docs/business-analyst/**`, `docs/archive/**`
- Generated artifacts: `artifacts/**`
- Backend/worker tests that embed RTL samples for tokenizer or budget checks: `src/backend/tests/**`, `src/apps/worker/test/**`

Runtime product localization lives in those application resources and does not change the language of the English execution-package docs under `production/`, `contracts/`, `cursor/`, or non-locale `docs/`.
