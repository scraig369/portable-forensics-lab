# Portable Forensics Lab | Beta 3 instruction manual

## 1. Choose a host and download the kit

Use a clean training environment, invented people and practice documents. Install the application once. The host keeps the database and runs the website. Other computers use a browser.

### Choose one mode

**1 · Solo** — One computer stores the database and files. Open http://127.0.0.1:8843 on that computer. This is the quickest first test.

**2 · NAS** — One computer keeps the database. A dedicated mounted folder stores case files. Use the same local address as Solo. Prepare storage on page 2.

**3 · Shared** — One server keeps the database. The NAS stores case files. Each workstation connects to the server over HTTPS. Complete both sections on page 2.

Keep the chosen mode and launcher for the life of the test. Docker modes share a state volume. A native installation has separate state. Switching modes or launchers does not move data.

### Get the release

1. Obtain the **0.1.0-beta.3** kit and matching **.sha256** file from the pilot coordinator. Choose the file ending in **-bundled.zip**. GitHub’s automatic source archives omit the package files.
2. In PowerShell, open the download folder and run the command below. Compare all 64 characters of the hash with the first value in the checksum file. If they differ, download a fresh copy and check again.

    Get-FileHash .\Portable-Forensics-Lab-0.1.0-beta.3-bundled.zip -Algorithm SHA256

3. Use **Extract All** into a new local directory. Open the folder containing **Start-Lab.cmd**. Keep the **wheels**, **app** and **private** folders in place. On Linux, use sha256sum -c with the checksum filename before extracting.

### Host requirements

Windows needs Docker Desktop running Linux containers with BuildKit and Compose v2 on x86-64. The bundle supplies 29 Python packages. Docker retrieves python:3.13-slim on the first build unless already available. Allow access to the image registry. Client PCs need only a browser. Native Linux and WSL instructions are on page 3.

## 2. Prepare storage and shared access

Solo users can proceed to page 3. The host operator completes these steps before first startup. Keep real evidence, production credentials and existing lab folders outside this pilot.

### Modes 2 and 3 · Dedicated mounted folder

1. Mount the share on the host using the lab's normal procedure. Create a new empty subfolder for this pilot. A storage-only NAS needs a separate application host.
2. The host needs to create directories, write, read, link and sync files, and remove temporary files and folders. Ensure new subfolders inherit these rights. Docker uses UID and GID 10001. Native Linux uses the operator’s account. Verify Docker can see the mount.
3. For Docker, copy **example.env** to **.env** beside compose.yaml. Show filename extensions and check the name ends in .env. Set PFL_NAS_PATH to the absolute path visible to the Docker engine. Mode 2 needs only that setting.
4. At setup, the host checks file identity, hard links, sync and readback. If these fail, preserve the failed directory and use a compatible mount for a fresh test. Keep the database on local host storage.

### Mode 3 · Shared HTTPS

1. Ask the network administrator for a private LAN IPv4 address and a DNS name that resolves to this host on each client. Obtain a test TLS certificate whose subject alternative name matches that name or the chosen IP.
2. Place the PEM certificate chain, leaf first, in **private/server.crt** and its matching unencrypted PEM key in **private/server.key**. Restrict access to the host operator and service. Keep the key on the server.
3. Set PFL_BIND to the private IPv4 address and PFL_HOST to the matching name or IP, without a scheme or port. Replace these examples with the lab's values.

    PFL_NAS_PATH=/mnt/lab-beta/files
    PFL_BIND=10.20.30.40
    PFL_HOST=lab.example.invalid

4. Trust the issuing CA on each test client. Limit inbound TCP 8843 to authorized test PCs. Open the printed HTTPS address after startup. Resolve certificate warnings before signing in. Verify an unauthorized workstation cannot connect.

## 3. Install and start the application

Prepare your optional logo first. Save a still PNG as **private/logo.png**, under 4 MB and at most 10 million pixels. Without a logo the host creates a badge from the first four characters of your code.

### Windows with Docker Desktop

1. Start Docker Desktop and wait for the Linux engine. Double-click **Start-Lab.cmd**. Choose the mode from page 1, then choose **1 · Install or start**. Keep the console open while the image builds.
2. Complete the prompts on page 4. When startup finishes, open the printed address in a browser. For a shared site use the host name from each client.
3. After reboot, start Docker Desktop and repeat the same mode and action. The installer checks the existing site. If setup asks you to create a new manager unexpectedly, stop and check the selected installation.

### Linux with Docker Compose

Run these commands from the extracted directory. For mounted modes, replace every occurrence of solo with nas or shared. Complete the wizard when setup prompts you.

    docker compose build solo
    docker compose run --rm --no-deps solo setup
    docker compose up -d --no-build solo
    docker compose logs --tail 12 solo

### Native Linux or WSL

Use a regular account on a local Linux filesystem with Python 3.13, venv, pip and IANA time-zone data. The bundled packages target CPython 3.13 on x86-64 Linux with glibc 2.28 or later. Python 3.12 uses the online package index. For mounted modes, export the page 2 variables in your shell before each invocation and substitute the mode below.

    sh run-linux.sh solo setup
    sh run-linux.sh solo check
    sh run-linux.sh solo serve

Keep the terminal open while serving. Stop with Ctrl+C. If WSL cannot reach the intended private network interface, use a Linux or Docker host for shared testing.

## 4. Configure the lab and users

The wizard runs on the host. Press Enter to accept a displayed default. Choose the organization, short code, time zone and stations carefully. The wizard fixes those values when you create the site.

### Complete the setup prompts

1. **Lab name and organization.** Try Harbor Training Lab and Training Department. The display name can contain up to 55 characters. The organization can contain up to 80.
2. **Short code and time zone.** Use up to 12 letters or digits, such as HTL. Choose an installed IANA zone such as America/Chicago or UTC. Confirm the local time on your first practice entry.
3. **Acquisition stations.** Enter 1 to 20 unique labels separated by commas, such as Bench A,Bench B. Start each with a letter or digit. Use up to 10 letters, digits, spaces or hyphens per label. Other and Faraday Box are reserved.
4. **Features.** Answer y or n for Statistics, Lab Resources and witnessed typed signatures. The last option lets participants rehearse typed acknowledgments.
5. **Manager.** Enter a username, fictional first and last names, and a training email such as manager@example.invalid. Enter a unique password of 14 to 128 characters twice. The console hides the characters.

### Verify the installation

Sign in as manager. Open **Administration → Installation details**. Confirm the logo, lab name, mode, time zone, stations and features. Under **Evidence folders**, check the practice receipt year using the steps on page 8.

### Add an examiner

In **Administration**, create a fictional examiner account with a temporary password. Open a second browser profile or authorized workstation. Sign in as the examiner, change the password and confirm that Administration is restricted. Keep the manager session open separately.

### Change branding or options

On Windows, retain or replace private/logo.png, select the original mode and choose **2 · Change branding or features and restart**. To restore the generated badge, move the PNG outside the installation first. Disabled modules retain their records. Check the login screen and a new report after the restart.

## 5. Run a practice case

Prepare two harmless PDFs and a test image. Use fictional information for every person, identifier and event. Keep the manager and examiner in separate browser profiles.

### Intake and custody

1. As manager, review agencies, selection lists and legal scope templates in **Administration**. Duplicate the Computers template and revise a training category. Keeping the name creates another version.
2. Go to **Cases & Evidence → Create case**. Use PRACTICE-01 as the incident. Choose the training agency, case type and examiner. Leave the manual folder reference blank. Save, then expand **Additional case details** to confirm the case folder. If setup is pending, follow page 8.
3. Start an evidence submission. Add a fictional physical device. Select its photo count under **Photography** and save a test image as described on page 8. Attach a practice consent PDF and incident report in their respective categories. Open each to check the upload.
4. Review scope, inventory and receipt prompts. Enter fictional participants and locations. If enabled, rehearse both typed signatures. Check **Cases & Evidence → Chain of Custody** and inspect the receipt.

### Examination and reporting

1. As examiner, open **Examinations → Acquisition Log**. Record a practice acquisition, station and outcome. Start an examination for the item and record a bench note with the test image. Refresh and confirm the note persists.
2. Go to **Reports & Release** and start a draft. Select the item, add a sample finding and review the inventory. Preview the PDF and inspect the Word output where available. Check branding, time, item and finding.
3. Open **Digital Whiteboard → My Assignments** and review the case status. Try Statistics and Lab Resources if enabled. Sign out of one browser and confirm the other session stays open.

### Acceptance check

Restart the host. Reopen the case, intake photo and both PDFs. Check the saved note, custody history and examiner access. On mounted storage compare retrieved files with the originals. On a shared site try simultaneous edits to a disposable record. Record results using BETA.md.

## 6. Stop, recover and troubleshoot

Keep a matched backup of local state and case files before testing recovery. The beta provides manual backup instructions. The host operator schedules and performs backups.

### Stop and restart

**Windows** — Select the original mode and action 4 for status, action 3 to stop or action 1 to start. Keep the extracted folder for subsequent starts.

**Linux Docker** — Run docker compose stop solo. For settings, run docker compose run --rm --no-deps solo settings while stopped. Restart with docker compose up -d --no-build solo. Substitute the original mode throughout.

**Native** — Stop with Ctrl+C. Run sh run-linux.sh solo settings while stopped to change options. Use the check and serve commands on page 3 to resume.

### Restore rehearsal

1. Stop the host and verify it is idle. For Docker, preserve the full database volume and the files volume for Solo or the complete mounted test directory for NAS and Shared. Include all hidden files. Avoid commands that delete volumes.
2. For native installs, save ~/.local/share/portable-forensics-beta/state and its sibling files directory or the full mount. Preserve paths and storage markers. Protect the settings, logo, original package and any server key separately.
3. Restore the matched set to an isolated host using the same version and mode. For Docker run docker compose run --rm --no-deps solo check with the correct mode. Start the host and open a known attachment before resuming.

### When a check fails

**Build stops** — Confirm Linux containers, Compose v2, image access and all 29 wheels. Re-extract a verified package if a hash fails.

**Storage mismatch** — Stop and reconnect the correct mount. Preserve the identity marker. Avoid initializing a replacement directory over existing files.

**Cannot sign in** — Check host status, exact URL, client trust and port 8843. Check that another host is not already using the site.

**Report a problem** — Stop if records disappear, access is wrong or files land in the wrong directory. Give the coordinator the version, mode, OS, browser, step and expected and observed results. Omit private data and credentials.

## 7. Use a Microsoft Forms response

Beta 3 uses manual intake. A staff member reviews each response and enters the accepted information. Submitting a form does not create a case or record custody. Saving the accepted case in the app with a blank manual folder reference starts folder setup.

### Prepare one fictional request

Use a mock response for training. If you have a separate test form, open it in Microsoft Forms, select **View responses**, then **Check individual results**. Choose a single fictional response. Keep live forms and real submissions outside this exercise.

### Transfer the fields

1. In **Cases & Evidence**, search for the agency case number, such as FORMS-001. Review matching cases and the requesting agency before creating another case. Multiple cases can share an FPR.
2. Choose **Create case** for a new request. Copy the request title into **Case name** and the incident identifier into **Agency case number**. Select the corresponding **Requesting agency** and **Case type** from the configured lists.
3. Enter the optional agency reference and FPR only when supplied. Have the lab select the **Primary examiner**. Use the practice receipt time in the configured lab time zone. The form submission time describes a separate event.
4. Save and reopen the case. Compare its title, agency and identifier with the response. Start a submission for the item description and requested work. Review each supporting document separately. Complete scope and custody checks on page 5.

### Check for duplicates

Revisit the same response and repeat the search. Verify that the saved case can be located and that you created only one record. If the form changes, review the correction manually against the existing record.

For response navigation, see Microsoft Support's [Check and share your form results](https://support.microsoft.com/en-us/forms/check-and-share-your-form-results).

## 8. Prepare a year and save a photo

The host prepares the current and next years at startup. It can prepare another year when you save a case. The receipt date in the lab’s time zone determines the year. Existing case folders stay in place.

### Add a year in advance

1. Sign in as a manager. Open **Administration → Installation details → Evidence folders**. Enter a year from 1900 to 9999, such as **2028**.
2. Leave **Copy template from** at **Standard empty layout** for the usual folder structure. To reuse practice reference files, select a verified year such as 2027 while the destination is new or empty, before automatic setup. Only the **a_1_template** contents carry over.
3. Select **Prepare and check year**. Wait for confirmation before adding files. To recheck an existing year, leave the default selection. The check preserves its template and cases.
4. Look for **2028 Evidence Files** beside the earlier years. Each case goes directly inside its year beside **a_1_template**. Keep the same mount.

### If the case says “Evidence folder pending”

Keep the saved case. Ask the host operator to check the mount and permissions inside new subfolders. Preserve partial files. Have the manager check the year, reopen the same case and select **Retry folder setup**. Confirm the path under **Additional case details → Case folder**. Never submit the case again to fix a folder.

### Photograph a practice item

1. In the submission, select the item’s **photo count**. Select **Start / switch camera**, then **Capture photograph**, or select a harmless JPEG or PNG. Check the preview and choose a category such as **Front**.
2. Select **Save photograph** once. Wait for gallery verification. The original goes under **3_Reports → Attachment_C-Case_Media_Exhibits → Device Photos**.
3. If the save is uncertain, the app checks the gallery once. Keep the tab and selection open. For a storage warning, ask a manager to check the case folder and year in another tab. Use **Refresh gallery** in the original tab. Check the name, source, category and time. For an existing match, choose **Continue without resending** if offered. Never resend a confirmed save.
4. Only after verifying the original is missing and resolving any storage issue, select **I checked the gallery. Enable retry**. Save the same selection once. Reselecting the image starts a new upload.
