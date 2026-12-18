# Cross-platform development and validation

The project uses several validation layers instead of trying to make one machine emulate every production environment.

## Validation layers

| Layer | What it validates | What it does not replace |
| --- | --- | --- |
| Local macOS checkout | fast edits, browser work, macOS sensor integration | Linux/Windows behavior or GitHub OIDC |
| Persistent Linux workstation/VM | clean Linux clone, pinned Python/Node toolchains, model/satellite test dependencies, filesystem/permission behavior | Windows, macOS LaunchAgent, GitHub-hosted identity/deployment |
| GitHub cross-platform matrix | clean native Ubuntu/macOS/Windows portable checks | heavyweight weather rendering and local hardware |
| Production Pages workflow | full Ubuntu render pipeline, external data access, R2 OIDC upload, storage guards and Pages deployment | native Windows/macOS hardware behavior |
| Future physical Windows/Linux hosts | native host, recovery and hardware-specific validation | canonical public CI/deployment |

The persistent Linux workstation is therefore a **preflight/integration host**, not the production authority. GitHub Actions remains the clean-room reference because every run starts from a declared environment and production OIDC credentials exist only there.

## One portable test command

`read_sensor.cli.scripts.verify` contains no shell-specific orchestration. It can be invoked from macOS, Linux or Windows:

```text
python -m pip install --require-hashes -r requirements-cli.txt
python -m read_sensor.cli.scripts.verify --profile portable
```

Portable checks include:

- local Markdown links;
- `git diff --check`;
- syntax parsing of all tracked Python files;
- Python tests for the station list and live-observation update;
- Typer command-line help, option and strict-integer parsing checks;
- frontend JavaScript syntax;
- JavaScript tests for SYNOP report decoding and map density;
- browser-side GeoJSON structure, coordinate and upload-limit validation;
- Worker route tests using a local SQLite database and an in-memory object-storage fake.
  These exercise request validation and malformed weather-provider responses, not live
  database or object-storage services.

Python 3.13 and Node.js 24 are the reference toolchain versions.

## Linux workstation with uv

Use a clone on a native Linux filesystem such as ext4 rather than a VirtualBox/shared host folder when validating permissions, symlinks and filesystem behavior.

With `uv` and Node 24 available in `PATH`:

```bash
git clone https://github.com/oliwertwister/read-sensor.git
cd read-sensor

uv run --no-project --python 3.13 \
  --with-requirements requirements-cli.txt \
  python -m read_sensor.cli.scripts.verify --profile portable

uv run --no-project --python 3.13 \
  --with-requirements requirements-cli.txt \
  --with-requirements model/requirements-ci.txt \
  python -m read_sensor.cli.scripts.verify --profile integration
```

The `integration` profile runs six test files requiring packages from `model/requirements-ci.txt`:

- `model/test_metpy_diagnostics.py` checks calculations used to derive weather fields from small sample forecast grids. It uses MetPy, a Python weather-calculation package;
- `model/test_zarr_cube.py` checks coordinate ranges/order, forecast-hour and pressure-level inputs, and shape validation before model grids are written;
- `model/test_render_icon_synoptic.py` verifies that temporary forecast-download failures are retried, permanent HTTP errors are not retried, and the retry limit is respected;
- `satellite/test_render_satellite.py` simulates failed image updates and checks that the previous good satellite images remain available;
- `satellite/test_history.py` checks that duplicate saved observations are replaced and older satellite-image history is removed when it exceeds the limit.

These are focused component tests, not a full weather-data download or production render. They do not contact DWD/EUMETSAT, test native FCI processing, or deploy anything. This profile runs only these four tests; it does not include the portable checks. Run the portable command separately, or use `--profile all` to run both profiles.

The corresponding transitive dependency sets are recorded in hash-checked files: `model/requirements.txt` for production model rendering, `model/requirements-ci.txt` for offline integration tests, and `satellite/requirements-native.txt` for optional native satellite processing. Their `.in` files are the human-maintained dependency inputs. `requirements-cli.txt` locks Typer and its runtime dependencies for all Python CLIs. `requirements-dev.txt` includes those CLI dependencies plus the Python lint/type tools and `uv`, which CI also uses to detect stale lock files. Dependabot proposes weekly dependency and GitHub Actions updates.

## Python quality and concurrency

The Python CI quality job runs Ruff's common error checks and Mypy over `read_sensor/cli/collector.py` and `read_sensor/cli/model/render_icon_synoptic.py`. Mypy checks function bodies, including bodies without annotations; this is an incremental type-checking boundary, not a claim that every Python function has a complete type contract. Expand the configured file list and annotation requirements as modules are verified.

The existing thread pools are limited to operations that wait on network reads or writes. Threads are appropriate for this I/O-bound work. The project does not add asynchronous I/O or multiple processes without a compatible asynchronous client or measured CPU-bound bottleneck; production processing already records step time, CPU use and peak memory for evidence before changing that design.

For repeated use, keep the clone and `uv` cache on persistent Linux storage. Refresh the clone from `origin/main` before validation rather than testing an old shared working tree.

## GitHub cross-platform matrix

`.github/workflows/cross-platform.yml` runs the portable profile on every pull request and push to `main` on:

- `ubuntu-latest`;
- `macos-latest`;
- `windows-latest`.

It is intentionally lightweight: no GRIB/FCI downloads, no R2 uploads and no Pages deployment. Its purpose is native OS/path/process compatibility.

The same workflow runs the four offline model/satellite tests and the Python lint/type/lock checks on Ubuntu. The full `pages.yml` workflow remains Ubuntu-only because it is the production data/render/deploy pipeline; pull requests do not receive production credentials or deploy.

## Documentation checks

Documentation is written and updated manually; the repository has no automatic documentation generator. When Markdown files change, `.github/workflows/docs.yml` runs `scripts/check_docs.py`. It checks links and image links in Markdown files already added to Git and confirms that links to repository files point to files that exist. It does not visit web addresses, check whether `#heading` links point to real headings, or verify that the documentation matches the code.

## Platform-specific boundaries

The sensor collector deployment is currently **macOS-specific**:

- `osx-cpu-temp`;
- `launchctl`;
- LaunchAgent plist;
- `install-schedule.sh`.

Those pieces should not be presented as a generic project bootstrap.

The Linux workstation cannot validate:

- macOS LaunchAgent or `osx-cpu-temp`;
- native Windows PowerShell/path/ACL behavior;
- GitHub-hosted OIDC claims or Pages deployment identity;
- physical-device drivers or bare-metal recovery;
- nested hardware virtualization when the VM host does not expose it.

GitHub-hosted runners cannot validate the real sensor hardware or persistent workstation state.

## Future Windows/Linux machine

When a separate machine is available, keep the same layered model:

1. run `python -m read_sensor.cli.scripts.verify --profile portable` natively on Windows and Linux;
2. run the model/satellite checks with `--profile integration` on Linux and, if dependency wheels support it, on Windows;
3. add hardware/recovery checks specific to that machine outside the portable suite;
4. keep GitHub-hosted CI as the canonical clean-room check;
5. keep production OIDC/deployment in GitHub Actions.

A public repository should not expose an unrestricted self-hosted runner to untrusted pull-request code. If a future physical host is attached to GitHub Actions, restrict it to trusted/manual workflows and explicit labels.
