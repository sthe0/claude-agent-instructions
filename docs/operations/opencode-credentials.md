# OpenCode provider and credentials

Difficulty removed: the OpenCode host needs a model provider and an API key, and a key that is copied into a repository, a generated config or a log spreads beyond the machine it belongs to. This page says where each setting is read from, where the key may live, and what the launch refuses. The code is `scripts/lib/opencode_host_config.py`; the decision is [ADR-0015](../adr/0015-opencode-host.md).

## The settings

| Setting | Meaning | Environment variable |
|---|---|---|
| `opencode-provider` | a table `{id, base_url}` naming the model provider | `AGENT_OPENCODE_PROVIDER`, as JSON |
| `opencode-model-low`, `opencode-model-medium`, `opencode-model-high` | the `<provider>/<model>` used for each model tier | `AGENT_OPENCODE_MODEL_LOW`, `_MEDIUM`, `_HIGH` |
| `opencode-credential-env` | the name of the environment variable that holds the API key (the name, not the key) | `AGENT_OPENCODE_CREDENTIAL_ENV` |
| `opencode-credential-file` | the path of a file that holds the API key; the launch requires mode 0600 | none: read from the file only |

A setting is looked up in the environment first and then in the file; the first source that holds it wins. The file is `opencode.local.toml` directly under the agent home. Nothing else is read: a file of that name in a repository, in memory or in the working directory is ignored, so a credential left there does nothing and is never copied.

`opencode-credential-file` is read from the file only. The gates deny the paths that file names; a path taken from the environment would be used by the launch and denied by no gate. `opencode-gate-bridge.py credential-paths` prints the paths the gates deny.

## Where the key may live

The key is named by a variable (`opencode-credential-env`) or kept in a 0600 file (`opencode-credential-file`). It stays in the environment or in that file and is never in the repository, never in a generated config and never in a log. The generated OpenCode config refers to the key by name, and the launch's output replaces the server password with a placeholder.

When no `opencode-provider` is set, the launch reads the `provider` block of the user's own OpenCode config, read only. If that block holds an API key by value, the launch refuses and names `opencode-credential-env` and `opencode-credential-file` instead. Only the launch makes this check: the spawn preflight does not look for a literal key.

Limit: the check reads only `apiKey` and `api_key`. A secret written literally into a provider's `headers`, or any other field, is not detected and would be copied into the generated config. Name such a value with `{env:NAME}` or `{file:PATH}`.

## What the launch and a spawn refuse

Both refuse with a named reason and never fall back to another host: no provider, no credentials, and (for a spawn) no model. The two check the credential differently:

- **Launch:** the variable named by `opencode-credential-env` must be set, or the file named by `opencode-credential-file` must be readable, be mode 0600 and be one of the paths the gates deny. A file that is not on that list is refused with the instruction to name it in `opencode.local.toml`. The launch also refuses a provider block that holds a literal key.
- **Spawn:** the variable must be set, or the file must be readable. It checks neither the mode nor the gates' deny list, and it does not look for a literal key.

Pass `--model <provider>/<model>` to a spawn or set `opencode-model-<tier>`. The reasons are listed in [opencode-defects.md](opencode-defects.md).

## Minimal example

```toml
# <agent home>/opencode.local.toml, mode 0600, never committed
opencode-provider = { id = "example", base_url = "https://llm.example.invalid/v1" }
opencode-model-medium = "example/model-name"
opencode-credential-env = "EXAMPLE_API_KEY"
```

Export `EXAMPLE_API_KEY` in the shell that launches the host; the key itself does not appear in the file.
