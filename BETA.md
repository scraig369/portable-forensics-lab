# Receiving lab walkthrough

**Portable Forensics Lab · 0.1.0-beta.1**

Use a clean host, fictional people, harmless test images and two practice PDFs. Do not connect this pilot to existing evidence, mail, online forms or production credentials. Choose one installation profile and record the operating system and mount type.

## First session

| Step | Action | Expected result |
|---|---|---|
| 1 | Follow the README. Set a unique name, short code, logo, time zone and station labels. | Your identity appears on sign-in and the dashboard. Administration → Installation details shows the selected settings. |
| 2 | Open Administration and create an examiner with a temporary password. Use a separate browser profile or the second computer to sign in. | The examiner changes the password. A manager-only page denies access. The manager remains signed in. |
| 3 | As manager, open legal scope templates. Duplicate the Computers template. Keep the name and save a revised training category. | The original stays intact. A second version appears. Changing the name instead starts version 1. |
| 4 | Choose Cases & Evidence → Create case. Use a fictional incident such as PRACTICE-01. Select your agency, type and examiner. Leave the manual folder reference empty. | The case appears for the examiner. A second incident can use the same FPR. |
| 5 | Open the case, start an evidence submission and add a fictional item. Under supporting documents, add a consent PDF and an incident report. | Both PDFs open. The receipt year's case directory contains separate legal-process and incident-report folders. |
| 6 | Use the submission's scope review, inventory and custody screens. Follow the prompts for receipt. Use only invented participants and locations. | The custody history records the event. If enabled, rehearse both typed entries and inspect the printable receipt. |
| 7 | Start a practice acquisition and record an outcome. Start an examination, make a bench note and add a harmless image. | The item history shows the intended station, time and events in order. The saved note survives a refresh. |
| 8 | Open Reports & Release and create a draft. Choose a practice item, add a finding, review the inventory, preview the PDF and inspect the Word output where available. | The lab name and appropriate logo are visible. The draft contains only the selected fictional material. |
| 9 | Check Statistics and Lab Resources. Stop the host and use the settings wizard to switch a module off. Restart. | The module disappears from navigation and its direct path is unavailable. Re-enabling it leaves existing records intact. |
| 10 | Restart the host again. On a shared installation, refresh both workstations. | The same case, two documents, note and account permissions persist. Each browser signs out independently. |

## Physical checks before another test round

On the actual mounted filesystem, check that the chosen directory receives both files. Compare their contents with the originals. With the app stopped and a recoverable copy available, have the host operator simulate an unavailable mount. Startup should stop until the original storage is back. Never edit an identity marker.

For a shared installation, check certificate trust from both authorized clients and verify an unauthorized workstation cannot reach the service. Exercise simultaneous edits using synthetic records. Confirm stale edits are handled without losing newer work. Verify recovery of a stopped copy before extending the pilot.

## Feedback

Report the version, mode, host OS, browser, mount type, step number, expected result and observed result. Include the smallest repeatable example. Remove names, addresses, credentials, service keys, case contents and identifying screenshots. Stop testing if records disappear, permissions are wrong or documents land in an unexpected folder.
