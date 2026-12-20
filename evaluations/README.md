# Evaluation handover

[Read the finalized scorecard and evidence](evidence/README.md) directly on GitHub. No installation or API key is required to read the files.

## View the same results in the dashboard

The dashboard reads local JSON under `runtime/evaluations/runs`. There is no import button or automatic sync. Use this one-time copy in a fresh Windows checkout. The guard stops if local history already exists. Choose a different fresh folder if necessary. Python 3.11+ is required. These commands use PowerShell.

```powershell
git clone --branch feature/lekshmi-evaluations https://github.com/prashantykole17/learning-pilot.git LearningPilot-Eval
if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
Set-Location LearningPilot-Eval
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-coach.txt
if (Test-Path runtime/evaluations/runs) { throw 'Existing history. Use a fresh checkout.' }
New-Item -ItemType Directory -Force runtime/evaluations | Out-Null
Copy-Item -LiteralPath evaluations/evidence/runs -Destination runtime/evaluations/runs -Recurse
$env:LEARNING_PILOT_DISABLE_AI = '1'
.\.venv\Scripts\python.exe -B -m evaluations.run_evals --history
.\.venv\Scripts\python.exe -B -m learning_pilot --port 4173
```

Open [Admin — Evaluations](http://127.0.0.1:4173/#evaluations) below Profiles. If the port is in use choose another port and update the URL. Expand GT-07 to inspect the curriculum and assessments. Select a history entry to see a previous attempt. The snapshot is finalized. A fresh run changes the local latest-attempt view. The versioned evidence remains unchanged.

Admin is a label without access control. Keep this local. The app creates its own local database. Evaluations use separate temporary databases. Do not share runtime folders or credentials.

## Offline verification

Run from the checkout in another terminal. History and report commands only read results. The engineering tests include simulated service tests. They do not validate live model behavior. Tests requiring MiniLM can skip when it is absent.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B -m evaluations.run_evals --list
.\.venv\Scripts\python.exe -B -m evaluations.run_evals --report-only --run-id 20261219T131905-1ce5f5c4f7bd46548612024fceff931b
```

To create new deterministic results use `--offline --group deterministic` with the same runner. GT-11 and GT-12 are known failures, so this command can exit nonzero. New executions save JSON and Markdown. Pending human criteria can be reviewed once with a comment through the dashboard. CLI reviewers can use `--review CASE ASSERTION pass` or `fail` with `--run-id ID`.

## Optional local semantic model and live testing

For full local embedding coverage the existing optional dependencies and pinned MiniLM download are available with these commands. Downloading the model needs network access.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-semantic.txt
.\.venv\Scripts\python.exe -B -m learning_pilot.embeddings
```

Only with separate spending approval, open a new terminal without the offline override, configure your own OpenAI credentials as described in the [project README](../README.md), and start the app again. The CLI supports `--live --case GT-09`, `--live --group golden`, `--live --group red-team` or `--live --all`. Confirm costs, research and temporary curriculum approval when prompted. GT-06 creates a paid prerequisite before measuring reuse. CLI and dashboard share execution, scoring, history and an exclusive run lock. Never commit new runtime data.
