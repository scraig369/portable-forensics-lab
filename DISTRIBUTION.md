# Distribution notes

## Beta 1

This is a separate, fresh-install training edition. The application includes manual intake, evidence registration, custody, scope templates, acquisition and examination logs, bench notes, reporting, account administration and optional modules. It uses one local database and supports local or dedicated mounted file storage.

The training build deliberately excludes organization-specific online intake and unattended jobs. It does not migrate or upgrade another installation. Never deploy it over an existing lab.

### Verification

The included test suite exercises the application with temporary files. It covers manager and examiner sign-in, login rotation, authorization boundaries, station configuration, scope duplication, shared FPR values, upload replay and download, evidence routing, repeated local times, storage identity and synthetic Word and PDF output. The native launcher test uses a disposable home and a real loopback-only HTTP server.

Run on Linux with a matching Python environment, the dependencies in `requirements.txt` and the additional test client `httpx==0.28.1`. Leave local port 8843 free for the last test. The three smoke tests run without network access and use separate temporary storage. The shared test generates a temporary certificate and exercises the application through an in-process HTTPS client.

```sh
python -I -B tests/smoke.py solo
python -I -B tests/smoke.py nas
python -I -B tests/smoke.py shared
python -I -B tests/host.py
```

These tests do not demonstrate compatibility with any particular NAS, real LAN trust, Docker Desktop, or local custody policy. The receiving environment needs its own checks in [BETA.md](BETA.md).

### Publication review

1. Review ownership and redistribution rights for application code, names, templates and dependencies. No public software license is selected in this package. Agree on evaluation terms with the receiving lab before sharing.
2. Start with the clean repository. Never commit a deployed directory, private logo, server credentials, settings or case files. Inspect staged paths and the final ZIP before release. The private folder should contain only its README.
3. Tag a reviewed commit and run `python tools/package.py` from the repository. The packager reads committed files from Git and refuses unrecognized paths. It writes the ZIP and checksum outside the repository, in a sibling outputs folder by default. A clean extracted ZIP can run the application without Git.
4. Test the extracted ZIP and send only the reviewed, clean ZIP and checksum through an approved channel. Provide the intended version, training-only restriction and feedback route.
5. Before any operational use, conduct a separate review of local access, transport, backups and restore, retention, workflow, storage behavior, dependency maintenance and reporting. The beta carries no production approval.

### Bundled resources

The four unmodified Liberation Sans font files and their copyright and license notice live under `app/report_templates/fallback`. The PDF renderer checks their hashes. Word output requests Arial. No Arial binaries are supplied. The bundled kit includes unmodified Python wheels with their original metadata and license notices. The container base is obtained separately. Product names in tool selections identify interoperability examples.

### Rebuilding the bundled kit

From the repository on x86-64 Linux with CPython 3.13, download the locked packages into a clean directory outside the repository. The packager checks every wheel against the committed hashes and includes the wheels in the ZIP manifest.

```sh
python -m pip download --only-binary=:all: --require-hashes -r runtime.lock -d ../wheels
python tools/package.py --wheels ../wheels
```

The resulting **-bundled.zip** and matching checksum are release assets. Use a fresh output directory when verifying an earlier build.
