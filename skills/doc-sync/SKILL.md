---
name: doc-sync
description: Update documentation affected by changes to code, commands, or configuration.
license: MIT
---

# Documentation sync

1. Inspect the change and list the commands, options, file paths, and behaviors it affects.
2. Search the repository's Markdown files for each affected item.
3. Update only the documentation that is now inaccurate or incomplete.
4. Run any changed command when it is safe to do so, and replace outdated example output.
5. Run `python3 scripts/inventory.py --strict` to check local references.

Report the documents you changed and any documentation you could not verify.
