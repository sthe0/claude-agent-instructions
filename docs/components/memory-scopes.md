# Memory scopes

> The three scopes the system writes durable experience into — personal, global engineering, and project — and the leaf-and-index shape they all share.

See the [memory model](../concepts/memory-model.md) for why Core stores durable experience. Check authorization first. Before writing, resolve the actual path, audience and sharing model. A report-only task excludes memory changes.

| Scope | Location | Purpose |
|---|---|---|
| **Personal** | In the default Claude installation, `~/.claude-agent/projects/<cwd-hash>/memory/` if private | User preferences and private continuity. A path linked into a project follows the project's sharing rules. |
| **Global engineering** | [memory-global/](../../memory-global/) | Reusable engineering patterns and runbooks. Loading the index depends on the client. |
| **Project** | `<project>/.claude/agent-memory/` or its configured target | Project-specific conventions, operational facts and runbooks for the permitted audience. |

Keep one short `MEMORY.md` index linking leaves or nested indexes. For schema details see [leaf forms](../../memory-global/leaves/leaf-schema.md), [temporal metadata](../../memory-global/leaves/memory-temporal-frontmatter.md) and [index hierarchy](../../memory-global/leaves/memory-hierarchy.md).

For a reusable difficulty, search before recording another case. Keep the incident description for matching and put the current action in `guidance`. Extending the context history updates `last_modified`. Change `last_verified` only after checking the advice. See [resolution and experience](../processes/resolution-and-experience.md) and [maintenance checks](../../scripts/README.md#memory-maintenance).
