# Portable Forensics Lab

Track a practice case from intake through chain of custody, acquisition, examination, bench notes, reporting and release. Customize the lab name, logo, acquisition stations and optional modules. One host runs the app and stores the database. Workstations use a browser.

## Beta 3 training kit

**[Download the Beta 3 kit](https://github.com/scraig369/portable-forensics-lab/releases/download/v0.1.0-beta.3/Portable-Forensics-Lab-0.1.0-beta.3-bundled.zip)** | [SHA-256 checksum](https://github.com/scraig369/portable-forensics-lab/releases/download/v0.1.0-beta.3/Portable-Forensics-Lab-0.1.0-beta.3-bundled.zip.sha256) | [PDF manual](https://github.com/scraig369/portable-forensics-lab/releases/download/v0.1.0-beta.3/Portable-Forensics-Lab-Manual-Beta-3.pdf) | [Read online](MANUAL.md)

Saving a case now prepares its A1 folder immediately. Managers can add evidence years and check that photos and documents can be saved. An interrupted upload keeps the selection open for a gallery check and a controlled retry.

**Training beta.** Use fictional records and a fresh installation. The kit contains all 29 Python packages for CPython 3.13 on x86-64 Linux. Windows hosts need Docker Desktop and access to the base image. GitHub's automatic source downloads omit the bundled packages.

![The case register showing six fictional training cases, their examiners and statuses](docs/cases.png)

<details>
<summary>View the manager dashboard</summary>

![Manager dashboard with pending submissions, practice case counts and power rack occupancy](docs/dashboard.png)

</details>

## Choose your setup

| Lab setup | Choose | Database | Case files | Open the app |
|---|---|---|---|---|
| One computer | 1 · solo | Local | Local | http://127.0.0.1:8843 |
| One computer plus a NAS | 2 · nas | Local | Dedicated mounted folder | http://127.0.0.1:8843 |
| Several workstations plus a NAS | 3 · shared | One host | Dedicated mounted folder | HTTPS on your host's name, port 8843 |

Install **one host** per lab. Use a new installation with empty storage. Keep the single SQLite database on that host. Never open a shared SQLite file from multiple workstations. The host can be a computer or a Linux NAS that can run the container and provide local storage. A storage-only NAS needs a separate host.

## Quick start on a Windows PC

1. Extract the ZIP to a new local folder. Open the extracted folder. Keep the files together.
2. For the Windows launcher, start Docker Desktop with Linux containers, BuildKit and Docker Compose v2. This path targets x86-64. Docker needs access to the python:3.13-slim image on first build. The bundled ZIP supplies the Python packages locally. Linux and WSL users can also use the [native setup](INSTALL.md#native-linux-or-wsl).
3. Optional branding goes in `private/logo.png` before setup. Supply a still PNG under 4 MB. Without one, the app builds a badge from the first four characters of your short code.
4. For either NAS choice, complete [the storage steps](INSTALL.md#mounted-storage) first. For multiple workstations also complete [the shared HTTPS steps](INSTALL.md#shared-https).
5. Double-click **Start-Lab.cmd**. Choose the installation mode, then **1 · Install or start**. Keep this window open during the first build.
6. Enter the lab name, organization and short code. Choose a time zone such as `America/Chicago`, `Europe/London` or `UTC`. Enter the workstation labels separated by commas. Use 1–20 unique names of 10 characters or fewer each, such as `Bench A,Bench B`.
7. Choose whether to enable Statistics, Lab Resources and witnessed typed signatures. Use fictional identities in the beta. Set the manager username and a unique password of 14–128 characters. Password entry is hidden. Keep it private. There is no default password.
8. Once the host prints its address, open that exact address in a browser and sign in. Go to **Administration → Installation details** and check the name, time zone, workstations, storage mode and enabled features.
9. Under **Evidence folders**, enter the receipt year and select **Prepare and check year**. Confirm the check succeeds before starting the [beta walkthrough](BETA.md). Use practice files and invented names.

Use the same launcher and mode for future starts. Action 2 stops that host, lets you change the display name, logo or feature switches, and starts it again. Keep your custom PNG in the private folder when changing settings. Action 3 stops the beta while preserving its data. Action 4 shows host status. Start the beta again after a reboot.

## What you can configure

- **Lab identity** appears on sign-in, navigation and report outputs. You choose the organization, code, time zone and acquisition stations at setup. These stay fixed for the installation to preserve existing records and paths.
- **Administration** manages users, agencies, selection lists, grant categories and legal scope templates. Start from Mobile device, Computers, Cloud and provider records, External storage or IoT devices. Checklists are editable training aids. Review them before relying on any workflow.
- **Optional features** are enforced by the host. When a module is off, its data stays in the database. The intake, custody, examination and report workflows remain available.
- **Evidence folders** are organized by receipt year in the lab’s time zone. Saving a case with the manual folder reference blank creates its folder from the annual A1 template. The host prepares this year and next year at startup. A manager can [add or check a year](INSTALL.md#evidence-folders) such as 2028 before the first case comes in.
- **Reports** use Liberation Sans for PDFs and request Arial for Word. The first build uses neutral report layouts. Supply your own fictional CV and glossary if testing those paths.

## Beta boundaries

See [manual intake from Microsoft Forms](MANUAL.md#7-use-a-microsoft-forms-response) for practice responses. Automated Forms intake, live mail, identity-provider integration, automatic backups and automatic retention are outside this release. No existing lab accounts, records, report master, credentials or deployment configuration are required. Use separate fictional copies of any materials you test.

One worker serializes application requests. Test with a small group on an isolated lab network. A slow upload may delay other requests. Back up your site data as described in [Installation and recovery](INSTALL.md). The app does not provision a certificate authority, firewall rules or NAS permissions.

For test coverage, limitations and release review, see [Beta walkthrough](BETA.md) and [Distribution notes](DISTRIBUTION.md).

## Feedback and contributions

[Report a bug](https://github.com/scraig369/portable-forensics-lab/issues/new?template=bug.md) · [Suggest a feature](https://github.com/scraig369/portable-forensics-lab/issues/new?template=feature.md) · [Contribute a change](CONTRIBUTING.md)

Issues and pull requests are public. Use fictional examples and omit identifying details, credentials, real case data and private files.

## License

Portable Forensics Lab is available under the [MIT license](LICENSE). Fonts and bundled packages retain their [third-party terms](THIRD_PARTY_NOTICES.md).
