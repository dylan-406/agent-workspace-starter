---
name: release-check
description: >-
  Review a proposed release for failing checks, undocumented changes,
  and accidental disclosure of private information.
license: MIT
metadata:
  version: "1.0"
---

# Release check

This skill prepares a release report. It does not authorize publishing a release.

1. Run `git status --short` and record any uncommitted changes.
2. Run the checks in [the checklist](references/checklist.md).
3. Review the files that would be included in the release for credentials, personal data, and machine-specific paths.
4. If documentation needs changes, use [doc-sync](../doc-sync/SKILL.md).

Return a short report with the commit reviewed, checks passed, checks failed, and checks not run. Mark the release as blocked if any required check fails.
