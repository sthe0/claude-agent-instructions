---
name: mirror-working-caller-before-bypass
description: "Use a working caller to diagnose environment differences. Reuse its setup only within the approved identity, resource and operation."
type: feedback
created: 2026-06-14
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Compare a working caller before changing the environment

**Difficulty (functional ground):** code fails inside a constrained environment (a porto/YT job, a sandbox, a frozen base layer) because some *ambient* it needs is absent — a vh3 graph-context, a session/profile context, secrets, a quota, or a path that exists only on the launcher. The tempting fix is a local shim: an env-var, an explicit-quota argument, a hardcoded path. That shim reimplements — usually incorrectly — what a **working caller elsewhere already does correctly**, and it tends to fix the symptom one layer up while the real cause (wrong context, wrong path) stays.

**Rule.** Compare the failing call with a working one. Check the execution identity, profile, directory, mount, quota and configuration sources. Successful access under a different identity grants no authority to copy its credentials or permissions.

**How to apply**
- Name the missing ambient precisely (e.g. "`find_or_create_stored_data` reads `context.quota` from a vh3 graph-context that does not exist inside a porto-job").
- Grep for a function/command that does the same thing and *works* (e.g. the client publish path, a `run_*_only` reference). Read how it sets up context — usually a `with <profile>.context()`, an explicit client object, or a baked path.
- Reuse the supported setup only if the intended account has the required access. Test the narrowest operation within scope.
- For a real capability gap, explain the missing requirement. Seek authorization for changes to access, publication, storage or quota.

**Contexts**
- **A past val-eval in-job publish ticket** (2026-06-14): a developer added an env shim so an in-job executable upload could get a quota without the graph-context. The working client publish path simply ran the register/start under `with profile.context()`; mirroring that (drafting the executable in-job + `profile.context()`) replaced the shim and was correct. Separately, the real secret-resolution unblocker was a **baked internal-VCS profile path** valid inside the job's FS, not the launcher's `/wt` mount — another "use what the working path uses" instance. Full saga: project `experience/2026-06-14-val-eval-in-job-publish.md`.

Related: shared-entry-point default rule in `skills/specializations/developer/SKILL.md` § While developing; verify-the-load-bearing-axis (don't trust a green static check for a runtime-context failure).
