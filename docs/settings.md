# Settings

English | [日本語](settings.ja.md)

## Settings and trust

Settings are layered in this order (later wins), and only the values not set there are filled from
`.env` and the environment:

1. `~/.satsuma/settings.json` (user settings; move it with `SATSUMA_CONFIG_HOME`)
2. `.satsuma.json`
3. `.satsuma/settings.json`
4. `.satsuma/settings.local.json`

The provider and model chosen last are the exception: `provider.kind`, `provider.base_url` and
`provider.default_model` in the user settings win over files 2–4.

Files 2–4, `.env`, `.satsuma/memory.md` and the skill folders are taken from the nearest directory
that has them, searching from the working directory up to the git root (only the working directory
outside git). `.satsuma/policy.md` files are stacked instead: the rules of every `policy.md` from the
git root down to the working directory apply, so a Deny at the root still holds in a subdirectory.
The base mode comes from the nearest file that sets `mode:`.

`.env` values are written into the process environment, so bash, hooks and LSP servers see them too.
Set `dotenv.into_environ` to `false` to use them only for SATSUMAESTRO's own settings and keys;
values that libraries read on their own, such as proxy settings, then work only from the shell.

Save files 1–4 and `.env` as UTF-8 without a BOM. When one of them exists but cannot be read at
startup, SATSUMAESTRO stops with the file and the reason instead of starting without those
settings: no read permission, a `.satsuma` folder that cannot be opened, or text that is not UTF-8
(a file written with `>` in Windows PowerShell 5.1 is UTF-16). A REPL that is already running does
not stop when one of them can no longer be read: the next turn starts with the settings that were
read before.

Session records, plans, the search index and other local state are written under `.satsuma/`. The
first time SATSUMAESTRO writes there, it adds `.satsuma/.gitignore` so that this state is not
committed; `settings.json`, `policy.md`, `memory.md` and `skills/` stay shareable.

Files 2–4, `.env`, `.satsuma/policy.md`, `.satsuma/memory.md` and `.satsuma/skills` can be committed
to a repository, and they can set hooks, MCP servers, LSP servers, the permission mode and the
endpoint. So SATSUMAESTRO reads them **only in directories you trust**.

- The first time you open a directory, `repl` asks: `y` trust and remember, `n` continue without
  them this time, `q` quit. Trust is recorded in `~/.satsuma/trusted.json` and covers everything
  under the root (the git root, or the directory itself).
- Non-interactive commands (`prompt`, `eval`, `config`, `mcp`, `rag`) never ask. In an untrusted
  directory they continue without those files and print one line on stderr.
- `satsumaestro trust` records, `trust list` lists and `trust remove` removes. `--trust` on `repl`,
  `prompt`, `session`, `eval`, `config`, `mcp`, `rag` or `doctor` trusts the directory for that run
  only. `doctor` shows the state on its `trust` line.
- In an untrusted directory, `a` (allow from now on) on a confirmation card lasts only for the
  session.
- Put settings you use everywhere, such as the provider endpoint, in the user settings (1).

### Instruction files

SATSUMAESTRO reads one instruction file at the workspace root (the git root; outside git, the nearest
ancestor with `.satsuma/` or `.satsuma.json`, or the working directory) and one in the working
directory, and adds them to the system prompt (one file if both are the same place). It does not
look at directories in between or above the root.

In each place it reads the first one found in this order. A `SATSUMA.md` means the `CLAUDE.md` and
`AGENTS.md` next to it are not read (empty files are skipped).

1. `.satsuma/SATSUMA.md` → `SATSUMA.md`
2. `.satsuma/CLAUDE.md` → `CLAUDE.md`
3. `.satsuma/AGENTS.md` → `AGENTS.md`

- The root comes first and the working directory second, so the working directory wins on conflicts.
- Up to 16,000 characters in total. Beyond that the text is cut, and the model is told which files
  were cut or left out (it can read them with `read_file` if needed).
- Instruction files are plain text that is never run, so they are read even in untrusted
  directories.

SATSUMAESTRO is not affiliated with Anthropic or OpenAI. It reads instruction files written for
other tools as they are, such as `CLAUDE.md` (Claude Code) and `AGENTS.md` (OpenAI Codex and
others), and follows some Claude Code conventions such as `<system-reminder>` tags. Other product
names are trademarks of their respective owners.

## Web search and web fetch

Both are **off by default** and are not shown to the model as tools. Their settings go under
`tools` (`tools.web_search` and `tools.web_fetch`). Settings at the top level (`web_search` and
`web_fetch`, as in 0.5) are still read for now, with a note at startup naming the file.

**Web search** (`web_search`) sends search terms written by the model to a third-party service, so
you choose the backend. A self-hosted [SearXNG](https://github.com/searxng/searxng) is recommended:

```json
{
  "tools": {
    "web_search": {
      "provider": "searxng",
      "base_url": "http://localhost:8080"
    }
  }
}
```

The repository has a ready-made Docker setup for SearXNG in
[`docker/`](../docker) (`make searxng-up` in a
clone). `"provider": "duckduckgo"` also works, but it uses DuckDuckGo's unofficial HTML page, falls
under its terms of use and bot detection, and may go silent after many requests. The environment
variables `SATSUMA_WEB_SEARCH_PROVIDER` and `SATSUMA_WEB_SEARCH_BASE_URL` work too.

**Web fetch** (`web_fetch`) reads a page at a URL. Turn it on with
`{"tools": {"web_fetch": {"enabled": true}}}` (or `SATSUMA_WEB_FETCH_ENABLED=true`). When on:

- It asks before the first fetch in a session, showing the host (refused in `prompt`).
- It never fetches non-public addresses (`localhost`, private ranges such as `10.x` and
  `192.168.x`, the cloud metadata address `169.254.169.254`), and checks every redirect the same way.
- It reads at most 2 MB of the body.

```json
{
  "tools": {
    "web_fetch": {
      "enabled": true,
      "confirm": "first-use",
      "allow_private_hosts": false,
      "max_bytes": 2000000
    }
  }
}
```

`confirm` is `first-use` (default), `always` or `never`. Set `allow_private_hosts: true` only to read
a server on your own network. To limit where it may go, list hosts in `allowed_hosts` (for example
`["docs.python.org", "example.com"]`): only those hosts and their subdomains are fetched, also
through redirects. An empty list (default) allows any public host. The host list and the refusal of
private addresses apply only to `web_fetch`: bash commands such as `curl` are not limited by them and
ask like other commands, unless a rule, the mode or an earlier `a` allows them. A rule naming the URL
in `## Allow` of `.satsuma/policy.md` (for example `- web_fetch when url glob: https://docs.python.org/*`)
passes without asking.

## Optional features

**Workspace search index (RAG)**: SATSUMAESTRO splits your code into chunks, embeds them and stores
them in a SQLite vector index (`.satsuma/rag.db`), so the model can search it by meaning with the
`rag_search` tool (available only when an index exists).

```bash
satsumaestro rag ingest                          # index the working directory (re-runs are incremental)
satsumaestro rag search "where is authentication done?"
satsumaestro rag stats
```

Embeddings run on local Ollama (default `bge-m3`; `ollama pull bge-m3`). Change them with
`SATSUMA_EMBED_BASE_URL` and `SATSUMA_EMBED_MODEL`. If the embedding server is unreachable, the
conversation goes on and only `rag_search` returns an error.

**Code intelligence (LSP)**: with a language server on your PATH, the `lsp` tool offers diagnostics,
go to definition, references, hover and more (Python: `pyright-langserver` or `pylsp`;
TypeScript/JavaScript: `typescript-language-server`; Go: `gopls`). Check what was found on the `lsp`
line of `satsumaestro doctor`. Any server can be set with `lsp.servers`, for example
`{"lsp": {"servers": {"python": ["uvx", "--from", "python-lsp-server[pyflakes]", "pylsp"]}}}`.
A language server is a separate program that reads your files, so SATSUMAESTRO asks before
starting one for each language (once per session; refused in `prompt`). Skip the question with
`{"lsp": {"confirm_start": false}}`.

**MCP servers**: add servers under `mcp_servers` in the settings, then check them with
`satsumaestro mcp list`:

```json
{
  "mcp_servers": {
    "files": {
      "transport": "stdio",
      "command": "npx",
      "args": [
        "-y",
        "@modelcontextprotocol/server-filesystem",
        "."
      ]
    }
  }
}
```

`transport` is `stdio` (with `command`, `args` and `env`) or `streamable-http` (with `url`). Tools
from MCP servers go through the same permission checks as built-in tools, and each call asks first
unless a rule in `## Allow` of `.satsuma/policy.md` names the tool.

**Skills**: put instructions for a recurring task in `<name>/SKILL.md` under `.satsuma/skills/`,
`.claude/skills/` (the same place as Claude Code) or `~/.satsuma/skills/`. The model sees the list
of skills and loads one with the `skill` tool when it fits the task.
