# Contributing to Portable Forensics Lab

Use fictional data for examples, screenshots and tests. GitHub issues, pull requests and their attachments are public.

## Report a bug or suggest a feature

Check existing issues first. For a bug, describe the smallest repeatable example, expected and observed behavior, release version, installation mode, operating system, browser and storage type. For a feature, describe the task, who performs it and how to tell whether the change works.

Keep case materials, real names, identifying paths, screenshots from installed systems, passwords and keys out of GitHub. For a security issue, use the repository's private vulnerability reporting form when available. Otherwise ask the maintainer for a private contact channel without posting sensitive details.

## Submit a change

1. Fork the repository and create a branch from main. Work on a clean development copy with a temporary home and disposable storage.
2. Keep the change focused. Preserve access checks, storage identity checks and custody history. Document any changes to installation or recovery.
3. Follow the [Linux test instructions](DISTRIBUTION.md#verification). Include a regression test when a bug could recur. List the profiles tested and any untested hardware or client behavior.
4. Review the diff and open a pull request. Explain what changed and how a reviewer can verify it. The maintainer reviews changes before merging.

Submit only work you have permission to contribute under the [MIT license](LICENSE). Identify third-party components and their terms in [the notices](THIRD_PARTY_NOTICES.md).
