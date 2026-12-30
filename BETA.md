# Receiving lab walkthrough

**Portable Forensics Lab · 0.1.0-beta.3**

Use a clean host, fictional people, harmless test images and two practice PDFs. Do not connect this pilot to existing evidence, mail, online forms or production credentials. Choose one installation profile and record the operating system and mount type.

## First session

| Step | Action | Expected result |
|---|---|---|
| 1 | Follow the README. Set a unique name, short code, logo, time zone and station labels. | Your identity appears on sign-in and the dashboard. Administration → Installation details shows the selected settings. |
| 2 | Open Administration and create an examiner with a temporary password. Use a separate browser profile or the second computer to sign in. | The examiner changes the password. A manager-only page denies access. The manager remains signed in. |
| 3 | As manager, open legal scope templates. Duplicate the Computers template. Keep the name and save a revised training category. | The original stays intact. A second version appears. Changing the name instead starts version 1. |
| 4 | Choose Cases & Evidence → Create case. Use a fictional incident such as PRACTICE-01. Select your agency, type and examiner. Leave the manual folder reference empty. Save and inspect Additional case details → Case folder before attaching any files. | The case appears for the examiner. Its A1 folder sits directly under the receipt year. A second incident can use the same FPR. |
| 5 | Start a submission and add a fictional physical device. Under Photography, open the photo count and save a harmless image. Attach a consent PDF and an incident report in the supporting documents. | The gallery verifies one original in Device Photos. Both PDFs open from separate legal-process and incident-report folders. |
| 6 | Use the submission's scope review, inventory and custody screens. Follow the prompts for receipt. Use only invented participants and locations. | The custody history records the event. If enabled, rehearse both typed entries and inspect the printable receipt. |
| 7 | Start a practice acquisition and record an outcome. Start an examination, make a bench note and add a harmless image. | The item history shows the intended station, time and events in order. The saved note survives a refresh. |
| 8 | Open Reports & Release and create a draft. Choose a practice item, add a finding, review the inventory, preview the PDF and inspect the Word output where available. | The lab name and appropriate logo are visible. The draft contains only the selected fictional material. |
| 9 | Check Statistics and Lab Resources. Stop the host and use the settings wizard to switch a module off. Restart. | The module disappears from navigation and its direct path is unavailable. Re-enabling it leaves existing records intact. |
| 10 | Restart the host again. On a shared installation, refresh both workstations. | The same case, intake photo, two documents, note and account permissions persist. Each browser signs out independently. |

## Additional evidence years

1. As manager, open **Administration → Installation details → Evidence folders**. Enter a new or empty year such as **2028**. If startup already prepared that year, choose another empty year. Use **Copy template from** to select a verified template with a harmless sample file. Select **Prepare and check year**.
2. Confirm the target year contains the selected A1 template and expected sample file, with no copied case directories. Repeat the check using **Standard empty layout**. The existing template and case files should remain unchanged.
3. On a disposable installation, save two fictional cases with different incident numbers and receipt times just before and after midnight on January 1 in the lab’s time zone. Choose a past year boundary if necessary. Verify the two folders are under their respective receipt years and the original practice case still opens.
4. If the case reports **Evidence folder pending**, preserve the existing record and any files. After the operator resolves the storage issue, run the year check, open the saved case as manager and select **Retry folder setup**. Verify a single case and folder. An examiner should have no permission to run the manager actions.

## If an intake photo save is interrupted

Keep the original tab open. Wait for the automatic gallery check. Resolve any storage warning in another tab and use **Refresh gallery** on the original screen. Check the name, source, category and time. If the image is already present, choose **Continue without resending** if available. Only if you verify the original is missing, choose **I checked the gallery. Enable retry** and **Save photograph** once on the same selection. Confirm one entry. Choosing the image again starts a separate upload.

## Physical checks before another test round

On the actual mounted filesystem, check the two PDFs and intake photo against the originals. Verify the host can write inside newly created case subfolders. With the app stopped and a recoverable copy available, have the host operator simulate an unavailable mount. Startup should stop until the original storage is back. Never edit an identity marker.

For a shared installation, check certificate trust from both authorized clients and verify an unauthorized workstation cannot reach the service. Exercise simultaneous edits using synthetic records. Confirm stale edits are handled without losing newer work. Verify recovery of a stopped copy before extending the pilot.

## Feedback

Report the version, mode, host OS, browser, mount type, step number, expected result and observed result. Include the smallest repeatable example. Remove names, addresses, credentials, service keys, case contents and identifying screenshots. Stop testing if records disappear, permissions are wrong or documents land in an unexpected folder.
