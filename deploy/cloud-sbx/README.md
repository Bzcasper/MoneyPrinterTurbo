# MoneyPrinterTurbo — Docker Agentic Platform cloud sandbox

## Installed and verified

- **Sandbox name:** `moneyprinterturbo-dev`
- **Agent kit:** Claude Code, Docker-managed sandbox microVM (separate from ROG local Docker)
- **Compute:** 4 vCPUs / 8 GiB RAM, `linux/amd64`, metered per second
- **Lifecycle:** 1-hour TTL with `stop` on timeout (keeps working filesystem); stop after use to limit charges
- **Cloud source:** `/home/agent/workspace/MoneyPrinterTurbo` on `main`, shallow partial clone from `https://github.com/Bzcasper/MoneyPrinterTurbo`
- **Python:** uv-managed CPython 3.11, locked dependencies, `ffmpeg`, and Redis fixture port 6389
- **Secrets:** local ROG configs and media deliberately excluded; provider/model calls are NOT part of setup
- **GPU:** not available inside cloud; for AMD Radeon use separately authorized ROG GPU bridge

## One-command management on the ROG

```bash
~/projects/MoneyPrinterTurbo-cloud/mpt-cloud status
~/projects/MoneyPrinterTurbo-cloud/mpt-cloud attach    # starts agent and enters sandbox (starts billing)
~/projects/MoneyPrinterTurbo-cloud/mpt-cloud smoke     # run targeted tests on cloud compute
~/projects/MoneyPrinterTurbo-cloud/mpt-cloud sync      # fast-forward GitHub main only when clean
~/projects/MoneyPrinterTurbo-cloud/mpt-cloud stop      # stop billing, retain sandbox files
```

To inspect the cloud work without starting an agent session: `sbx --cloud exec moneyprinterturbo-dev bash -lc 'cd /home/agent/workspace/MoneyPrinterTurbo; pwd; git status -sb'`. This command resumes a stopped sandbox.

**Important:** Cloud project changes are NOT automatically synchronized back to the ROG. Work from a new branch, validate changes, and transfer diffs or use an approved PR. Never overwrite the live ROG working tree. The cloud source copy has no access to local user files.

The published repo's `AGENTS.md` sets the coding and test rules. The sandbox's parent `CLAUDE.md` adds cloud-specific safety limits. Provider inference may incur additional charges independent of sandbox compute.

Docker docs: https://docs.docker.com/ai/sandboxes/cloud/usage/
