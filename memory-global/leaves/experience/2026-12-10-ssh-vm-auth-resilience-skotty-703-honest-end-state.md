---
name: 2026-12-10-ssh-vm-auth-resilience-skotty-703-honest-end-state
guidance: "Inventory which authentication paths still depend on a forwarded agent. Test each independently and report any remaining dependency."
description: "Removing the dev-VM's silent dependency on the Mac-forwarded ssh-agent: YAV_TOKEN default export, github on-disk key, an exactly-once outage monitor, and the honest record that oauth has no VM-side carrier left (file fallback removed by SKOTTY-703; manual Staff upload disabled; Skotty-only)."
type: reference
schema: difficulty/v1
generality: 0
generalized_into: []
resolution_confirmed_by_user: "user, resolution ask 2026-12-10, quality 4/5"
refs: [ssh-stale-forwarded-agent-sock-hang, yav-without-ssh-agent, swebench-ssh-oauth-keyring, 2026-07-01-ssh-agent-forward-mosh-orphan-loop-flapping]
plan_file: /home/the0/.claude-agent/plans/ssh-vm-auth-resilience.toml
created: 2026-12-10
last_modified: 2026-12-24
last_verified: 2026-12-10
---

# SSH VM auth resilience: SKOTTY-703 killed the oauth file fallback and Staff closed manual key upload — dependency removal and the honest end-state

## Difficulty
Dev-VM internal auth silently depends on the Mac laptop's forwarded ssh-agent: when the laptop sleeps or drops network, every agent-bound ya tool (fetch-token, swebenchcli, vault before the fix) wedges with no error, and the only cure is the user's manual re-login. Four documented incidents: 2026-07-03 (git wedge), 2026-11-08 (vault), 2026-12-06 (fetch-token and internal-PR CLI hangs, ~20 min diagnosis), 2026-12-09 (stalled eval run). The plan's central refutation arrived during execution: SKOTTY-703 (internal-monorepo rev 20990709, 2026-09-02) removed NewSSHAutoKeyring from the internal oauth library — the ~/.ssh/id_rsa file fallback documented 2026-08-31 no longer exists; agent-free oauth legs fail at 'create ssh-agent keyring'. A second-order refutation closed the remaining route at resolution time: Staff disabled manual SSH-key upload (user-observed UI notice 2026-12-10) — personal keys cannot reach Staff at all, Skotty is the only key source.

## Order & criterion
R1–R5 against the user's 2026-12-09 ask («ключи не отваливались и перезаход не был нужен»): R1 a VM-held RSA-4096 substrate with its carrier probed honestly; R2 YAV_TOKEN exported from .bashrc by default; R3 the github on-disk-key path pinned as a regression check; R4 agent-channel outages visible within minutes (one Telegram message per outage); R5 a Mac-side handoff checklist for the channel itself. P1 (never let the channel die) adapted: the laptop is a single point of failure no VM daemon survives, so remove the VM's dependency and harden the channel where it lives.

**Acceptance check:** With the agent removed (env -u SSH_AUTH_SOCK): vault succeeds from a fresh interactive shell; git ls-remote to github.com succeeds; fetch-token and swebench fail exactly at keyring creation (the honest SKOTTY-703 record, rc codes and error classes only); the outage monitor fires exactly once per outage; the Mac checklist is delivered. Registration clause of R1 honestly voided by the platform (upload disabled) — the probe recorded the dial route works and the signature stays rejected.

## Contexts

### 2026-12-10 — initial
- Where it arose: Any session on this dev-VM while the Mac sleeps; any plan that assumes a personal-key Staff registration route (closed — docs describing manual upload are stale); any ssh negative-control design: IdentityFile directives in ssh_config ACCUMULATE, so 'ssh -i /dev/null -o IdentitiesOnly=yes' still authenticates via the config key — the discriminating form is 'ssh -F /dev/null' plus explicit host/port (rc=128); any plan-review-topological run (must run from the project root — spawn-specialist refuses children cwd'd outside the parent transcript's project root).
- Working plan: Stage 1: RSA-4096 keypair at ~/.ssh/id_rsa (mode 600). Stage 2: .bashrc exports YAV_TOKEN ahead of the vault-cache block (interactive shells and tmux panes take the agent-free path by default). Stage 3: ssh-agent-outage-monitor.py under a 5-minute systemd --user timer — state machine in an atomic JSON, exactly-once Bot API sendMessage through the ccgram bridge's own bot, default text names vault only. Stage 4: battery.sh (agent-free consumer legs: vault rc=0, git rc=0, oauth legs rc=1 with keyring errors, infractl best-effort), a discriminating negative control, the Mac checklist (four sections grounded in sshd-journal evidence + the 2026-07-01 leaf), and three memory-leaf renorms to the post-SKOTTY-703 state. Internal-name specifics (tool names, the monorepo path, the ssh-agent-outage tooling leaf) live in the project memory — this leaf stays org-neutral by the repo's term ruleset.

## Cost
Engine-measured: $10.70 of $33.00 planned (0.32x), 130.7 min active wall-clock of 255.4; one replan cycle (operative x2) added a $4 review round

## Self-critique of the agent system
The plan's prescribed negative control was non-discriminating (ssh IdentityFile accumulation) — caught live and replaced, but it should have been caught at planning; the Staff-registration instruction relayed from internal docs led the user to a closed UI path — the hedge (the consult could not open the UI) fired and cost one round-trip, but consulting the live UI earlier (user screenshots) would have closed it before the trip; the replan cycle was paid by an execution-time anchor the reviews should have surfaced pre-approval.
