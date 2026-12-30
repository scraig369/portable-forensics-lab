# Installation and recovery

## Before setup

Keep a copy of the original ZIP. Use an isolated, disposable training environment. Check the ZIP against the SHA-256 supplied with the release. Extract into a clean local directory. Keep host secrets, the database and evidence out of source control. Never publish an installed directory.

Pick one mode for the lifetime of this installation. Each Docker mode uses the same project and state volume. Native Linux installations use a separate per-user home. Switching launchers does not transfer a site.

## Mounted storage

The **nas** and **shared** modes need a dedicated, empty folder on a mounted filesystem. The installer writes its own storage identity, case templates and case files there.

1. On the host, mount the share using your lab's approved mechanism. For a NAS that also hosts the container, choose a dedicated local directory there. Supply no share passwords in the app settings.
2. Create a fresh empty subfolder just for the beta. Keep its parent mount active before starting the app. Do not use the root of an existing evidence share. The Docker engine must be able to see the folder. An ordinary mapped Windows drive may be invisible inside the engine.
3. Give the host process access inside the dedicated training folder and its descendants. It must create directories, read and write files, sync changes, create hard links and remove temporary files and directories at every level. Check inheritance on new subfolders. The container runs as UID and GID 10001. Native Linux uses the operator’s account. Limit permissions to the training area. The app does not edit NAS permissions.
4. The app tests hard links, file identity, directory sync and readback. Many network shares and Windows drive mounts have different semantics. Use a compatible POSIX mount or keep files on a Linux NAS host if the test stops. An interrupted test may leave a uniquely named probe directory. Preserve any partial installation and diagnose the failed operation before trying another fresh directory.
5. Docker users should copy `example.env` to `.env` in the extracted folder and edit `PFL_NAS_PATH` to the absolute path the Docker engine can bind. For mode 2, that is the only field used. Native Linux users set the equivalent environment variable in the host shell.

Keep the database on a persistent **local** volume. A missing or changed storage marker stops access. Restore the correct mount. Never copy a marker to an unrelated directory, remove the check or initialize over the old files.

## Evidence folders

The host prepares the current and following years at startup using the configured time zone. A case received in another year can also trigger setup. To prepare a separate year in advance or check the actual share after a permission change, sign in as a manager.

1. Open **Administration → Installation details → Evidence folders**.
2. Enter a year from **1900** to **9999**, for example **2028**. Leave **Copy template from** at **Standard empty layout** to use the normal structure or check an existing year. To carry over a verified template, choose it while the target year is still new or empty, before automatic setup creates the standard layout. Review the source first. Only the contents of `a_1_template`, including any lab-supplied files, carry over. Existing templates and sibling case folders stay unchanged.
3. Choose **Prepare and check year**. Wait for confirmation. The check copies the template into a temporary case folder and tests the locations for photos, legal process, incident reports and other supporting documents. It creates no case record.
4. Confirm that the new year is alongside the previous one. For example, `2028 Evidence Files` contains `a_1_template` and each new case folder directly beneath the year. Keep the same storage root. Do not change `PFL_NAS_PATH` or move earlier cases to add a year.
5. Repeat the check after any mount or permission change. Being able to create a folder alone does not establish that the service can save a photo inside it.

**If the check fails**, preserve partial folders. Confirm the right volume is mounted and the host account can write in newly created subdirectories. Have the operator correct inheritance or restore the verified template, then check the year again. Never create ownership markers by hand, merge an unknown folder or discard an existing case. For a saved case showing a pending folder warning, return to that same case as manager and choose **Retry folder setup**. Confirm the assignment under **Additional case details → Case folder** before attaching files.

An interrupted template installation can leave a hidden `.pfl-year-incomplete` marker and block startup. Stop the host and preserve the entire affected year. Have the storage operator confirm that no case data or case associations exist for that year before setting the incomplete year aside intact and retrying with an empty destination. If there are existing cases, restore a matched backup instead. Never remove the marker to force an incomplete template into use.

If a photo or PDF is on disk but missing from the gallery, stop retrying. Preserve the original and any partial files. Have the operator compare the case folder with the app's attachment and audit records. The app blocks another upload into a folder with an unregistered app file.

## Shared HTTPS

Install once on the host. Other computers only need trusted browser access.

1. Reserve a private LAN IPv4 address on the host. Choose a private DNS name which each authorized workstation resolves to that host. Alternatively use a private IP address included in the certificate.
2. Have your lab issue an HTTPS certificate with an exact matching DNS or IP subject alternative name. Place the PEM leaf and intermediate certificates in `private/server.crt`, leaf first. Supply the corresponding PEM service key as `private/server.key`. The host needs a readable unencrypted service key. Keep it out of email and source control. Restrict filesystem access and protect the host disk. Do not copy the server key to workstations.
3. Trust the issuing CA on participating workstations through your normal IT process. Set `PFL_BIND` to the private LAN IPv4 address and `PFL_HOST` to the matching DNS name or certificate IP. Omit the scheme and port from the setting. Use the Docker `.env` file or exported native environment variables.
4. Allow inbound TCP 8843 only from the authorized test workstations. Verify the firewall rules for the host and container runtime. Keep this service off the public Internet. If WSL networking cannot expose the intended private interface, use a Linux host or the container profile.
5. Start **shared**. Open `https://your-host-name:8843` on each workstation. The exact host, scheme and port matter. Stop at a certificate warning and correct the name, chain or trust on the clients.
6. Have the manager use **Administration** to create a separate examiner account. Verify the temporary password must be changed and that manager-only screens stay restricted.

A forwarded cookie or copied data directory is never needed for the second workstation. The installer checks key pairing, validity dates and the host name. Browser trust and client access still require a test on the actual network.

## Docker Compose on Linux

From the extracted directory with Docker Compose v2 available, run these commands. Substitute `nas` or `shared` throughout when using mounted storage. Use the same mode each time.

```sh
docker compose build solo
docker compose run --rm --no-deps solo setup
docker compose up -d --no-build solo
docker compose logs --tail 12 solo
```

To change the name, logo or feature settings, stop the host, run the settings wizard and restart.

```sh
docker compose stop solo
docker compose run --rm --no-deps solo settings
docker compose up -d --no-build solo
```

For a stopped host, `docker compose run --rm --no-deps solo check` verifies the existing installation. The first build targets Linux x86-64 and Python 3.13 with wheel hashes in `runtime.lock`. The runtime runs as a non-root user. The build context excludes the private directory.

## Native Linux or WSL

Use a local Linux filesystem, Python 3.12 or 3.13, the matching venv and pip packages, and an installed IANA time-zone database. Open a terminal in the extracted folder. Run as a regular user. The first setup installs pinned dependencies into a private virtual environment. The bundled ZIP supplies them locally for CPython 3.13 on x86-64 Linux with glibc 2.28 or later. Other platforms and source-only installs need package access unless the exact packages are already present.

```sh
sh run-linux.sh solo setup
sh run-linux.sh solo check
sh run-linux.sh solo serve
```

Keep that terminal open. Open http://127.0.0.1:8843 in the host's browser. Stop the host with Ctrl+C. To reconfigure it while stopped, run `sh run-linux.sh solo settings` and start it again.

For the mounted profiles, use `nas` or `shared` in place of `solo`. Export the actual settings before every invocation. These are example values.

```sh
export PFL_NAS_PATH=/mnt/lab-beta/files
export PFL_BIND=10.20.30.40
export PFL_HOST=lab.example.invalid
```

The Windows launcher calls Docker. Native WSL uses the shell commands in a WSL terminal. If your environment lacks compatible wheels or mount behavior, stop and record the exact step for feedback.

## Protecting and restoring practice data

- Stop the host and verify that no second instance is using the files. For Docker, preserve the full `database` named volume and the `files` volume for solo mode or the entire mounted beta directory for other modes. Preserve all hidden files. Never use a volume-deleting cleanup command.
- For native Linux, save the full `~/.local/share/portable-forensics-beta/state` directory and either its sibling `files` directory or the complete mounted beta directory. Preserve the storage marker and original paths. Save your original install package, settings, logo and any server key separately with appropriate protection.
- Restore a matched, stopped set into an isolated environment using the same version and mode. Run the host check, open the dashboard and retrieve a known fictional attachment before relying on the restore. No backup schedule is included.
- If a start fails, preserve the state and files. Check for an already running host, port conflict, changed mode, read-only volume, missing marker, certificate expiry or name mismatch. Review the status output locally. Share only a sanitized error and version.
