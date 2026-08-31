# Volt Pilot

**AI-Powered PSCAD Simulation Automation**

Volt Pilot is an independent third-party engineering automation product. It
does not include PSCAD, bypass PSCAD licensing, or modify PSCAD executables.
Customers must install and license PSCAD separately.

## Existing application preserved

The PySide6 desktop workflow is organized under `desktop/`, with the original
CustomTkinter implementation preserved in `desktop/legacy_app.py`. The stable
root `app.py` launcher starts the PySide6 client; the root
`stkinter.py` file remains only as a backward-compatible launcher.

Every PySide6 launch begins with an application-modal legal gate that shows both
Terms of Service and Privacy Policy. The gate cannot be dismissed or continued
past until the user checks both acceptance boxes. The accepted versions and
timestamps are stored through Qt local settings; credentials and project data
are never stored there. The desktop shell provides modular Dashboard,
Simulations, Reports, AI Diagnostics, Notifications, Settings, About, Terms,
and Privacy pages.

- It **does not run PSCAD**. `FileMonitor` watches `monitor_folder` with watchdog and treats new `.csv`, `.txt`, `.out`, and `.log` files as completed PSCAD output.
- `PSCADFileHandler.process_file` reads that output, calls the existing `ReportGenerator`, and saves a DOCX report.
- `ReportGenerator` uses the existing Anthropic client for metrics and narrative generation.
- `SMSHandler` uses the existing Twilio client after a report has been saved.
- Configuration is `data/pscad_config.json` (created on first save); runtime
  data is kept separate from the source packages.
- Existing app logging uses Python logging plus the GUI activity list. The repair extension writes a JSONL audit trail next to backups.

## Automation architecture

`pscad_automation` is deliberately independent from the UI and report generator:

```
configured SimulationRunner -> ErrorCollector + PSCADProjectInspector
                         -> AIDiagnosticEngine -> FixEngine -> configured SimulationRunner
                                                               -> CompletionPipeline
                                                               -> existing report + SMS callbacks
```

AI output is data only. `FixEngine` validates it against an allowlist before touching a file. It takes a timestamped backup, records an audit event, then delegates a narrow parameter write to an explicit project adapter. `CompletionPipeline` invokes existing report/SMS callbacks only after process and output validation succeeds.

## Supported automatic fixes

- `time_step` (`reduce_timestep`)
- `simulation_duration` (`set_simulation_duration`)
- `solver` (`set_solver`: `default`, `robust`, or `stiff` only)
- `numerical_tolerance` (`set_numerical_tolerance`)
- `initialization_mode` (`set_initialization_mode`: `default` or `steady_state` only)

The included `JsonConfigurationAdapter` is a safe adapter for JSON export/test documents with a `simulation` object. It is not a claim of native PSCAD project write support.

## PSCAD formats

The repository contains no PSCAD project files, generated source, or PSCAD API integration, so no installed PSCAD version or actual format can be verified.

- Inspected read-only when confirmed text: JSON, XML, and text `.pscx` files.
- Metadata-only / adapter-export required: binary, proprietary, encrypted, or unparseable `.pscx` files and all unknown project formats.

Add a version-specific `ProjectAdapter` that uses PSCAD's supported automation API or a validated PSCAD export; do not write an adapter that rewrites opaque project files.

## Configuration

Existing config values continue to work. Environment variables take precedence
and avoid putting secrets in `data/pscad_config.json`:

- `SECRET_KEY`, `VOLTPILOT_API_URL`, `VOLT_PILOT_DATABASE_PATH`
- `CLAUDE_API_KEY`, `CLAUDE_MODEL`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`
- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`
- `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`
- `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`
- `PSCAD_INSTALL_DIR` (optional, otherwise Windows registry discovery is attempted)
- `PSCAD_AI_AUTO_FIX_ENABLED` (default `false`)
- `PSCAD_MAX_AI_REPAIR_ATTEMPTS` (default `3`)
- `PSCAD_AI_MIN_CONFIDENCE` (default `0.55`)
- `PSCAD_REPAIR_BACKUP_FOLDER`

The host application must create a trusted `SimulationRunner` from its PSCAD integration and a version-specific `ProjectAdapter`; no environment variable accepts an AI-controlled command. `RepairSettings.project_root` is required for repairs and confines project paths to that isolated root.

## Host integration

Instantiate `RepairOrchestrator` with a trusted runner, adapter, `AIDiagnosticEngine(AnthropicDiagnosticProvider(...))`, `FixEngine`, and `RepairSettings`. Wrap it in `CompletionPipeline`, passing existing report and SMS callbacks. Display the supplied status callback values directly: `RUNNING`, `AI ANALYZING`, `FIX PROPOSED`, `APPLYING FIX`, `RETRYING`, `SUCCESS`, or `FAILED — MANUAL REVIEW`.

To disable repair, use `RepairSettings(enabled=False)`; all failed runs then return `FAILED — MANUAL REVIEW` without a project modification.

## Tests

Tests use mock runners and temporary JSON project exports. They cover success validation, failure/log normalization, inspection (including opaque files), malformed AI JSON, provider absence, unsupported/invalid fixes, an allowlisted timestep repair, backup creation, low confidence, duplicate-fix prevention, retry termination, path isolation, invalid success output, and report/SMS callback completion. They do **not** execute PSCAD. Run from this folder with the project interpreter:

```
python -m unittest discover -s tests -v
```

## Known limitations

- PSCAD launch, completion signals, result channels, and project writes cannot be implemented truthfully without the installed PSCAD version/API and actual project artifacts.
- The existing watchdog workflow still treats file creation as report-ready; it is unchanged for compatibility. A PSCAD runner adapter should call the new pipeline for controlled repair behavior.
- XML inspection is intentionally generic and read-only; it does not assert that a particular PSCAD XML dialect is writable.

## Authenticated SaaS core

`backend/main.py` provides the authenticated FastAPI boundary for registration,
login, logout, health, and tenant-scoped project access. `saas_backend` stores
tenants, users, sessions, projects, simulations, reports, attempts, usage, and
audit events. Every customer-owned read requires the authenticated session's
tenant ID. SQLite is suitable for local development; production deployment
must use PostgreSQL and a managed secret store.

The storage path is generated—not accepted from a customer—and resolves under:

```
{PSCAD_STORAGE_ROOT}/tenants/{tenant_id}/projects/{project_id}/
```

Plans are centrally defined in `saas_backend/plans.py` (`STARTER`, `PROFESSIONAL`, `BUSINESS`, `ENTERPRISE`) and are the single place to replace with billing-provider entitlements. Customers have no method to set their own plan or limits.

The existing desktop UI has been changed to stop collecting or storing Claude/Twilio credentials. It reads owner configuration only from `ANTHROPIC_*` and `TWILIO_*` environment variables. Its existing recipient-number setting remains customer data; a production web service should retain it through a vetted encrypted-profile/secret-store integration rather than browser storage.

### Provider configuration

### Account and billing configuration

The FastAPI account boundary uses Supabase Auth for signup, email confirmation,
login, recovery, and session validation. It never stores passwords or local
authentication sessions for the production path. Apply
`database/migrations/001_account_system.sql` to create profile/subscription
tables and their RLS policies. Set `SITE_URL`, the Supabase URL/keys, and the
three Stripe price IDs (`STRIPE_PRICE_ID_STARTER`,
`STRIPE_PRICE_ID_PROFESSIONAL`, `STRIPE_PRICE_ID_BUSINESS`) before enabling
checkout. Stripe subscription lifecycle and failed-payment webhooks update the
subscription record; the service-role key is used only server-side for account
deletion.

Create owner-only clients on the backend and inject `AnthropicOwnerProvider` and `TwilioOwnerProvider` into `SaaSService`. Customer/API handlers call `SaaSService.diagnose` and `SaaSService.send_event_sms`; they must never instantiate SDK clients or return `OwnerSettings`.

`SaaSService` records a usage row even when AI fails. A Twilio failure produces an SMS failure record but does not alter the simulation status. SMS is restricted to application event types and E.164 numbers. AI context is allowlisted and bounded; it excludes arbitrary request fields, secrets, and filesystem content.

### Run locally

```powershell
Copy-Item .env.example .env
# Set SECRET_KEY to at least 32 random characters, then:
pip install -r requirements.txt
uvicorn backend.main:app --reload
python app.py
```

`app.py` launches the PySide6 Volt Pilot desktop shell. The original
CustomTkinter client remains available with:

```powershell
python "app custom tkinter.py"
```

Runtime configuration and generated logs are kept under `data/`; source code
is grouped in `desktop/`, `backend/`, `pscad_automation/`, and `saas_backend/`.

Desktop UI modules:

- `desktop/app.py` — Qt application entry point and terms gate
- `desktop/main_window.py` — navigation shell and worker orchestration
- `desktop/pages.py` — reusable page widgets
- `desktop/legal.py` — legal document loading and acceptance storage
- `desktop/config_display.py` — non-secret configuration status formatting
- `desktop/workers.py` and `desktop/legacy.py` — existing workflow bridges

The desktop client remains a compatibility client for the existing file-watch
workflow. A full hosted dashboard, billing integration, native PSCAD runner,
and production PostgreSQL repository are not claimed until their deployment
dependencies and PSCAD version-specific interfaces are configured.

## Windows packaging

Build the windowed executable with `pyinstaller packaging/VoltPilot.spec`.
`packaging/AppxManifest.xml` contains Store metadata placeholders. Sign and
build the MSIX only after replacing publisher identity and supplying Store
assets. `desktop/assets/volt_pilot.svg` is the source artwork; convert it to
the required ICO/PNG Store sizes before signing. PSCAD is never bundled.

## Legal and safety

See `legal/TERMS_OF_SERVICE.md` and `legal/PRIVACY_POLICY.md`; both identify
their version/effective date and require operator/legal review before
production release. AI output is treated as untrusted data,
validated against a strict repair allowlist, backed up before changes, and
never executed as code or shell commands.
