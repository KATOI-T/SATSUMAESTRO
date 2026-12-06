<p align="center">
  <img alt="" src="https://raw.githubusercontent.com/KATOI-T/SATSUMAESTRO/main/docs/images/icon.svg" width="180" /><br />
  <img alt="SATSUMAESTRO" src="https://raw.githubusercontent.com/KATOI-T/SATSUMAESTRO/main/docs/images/wordmark.svg" width="480" />
</p>
<p align="center">An agentic coding CLI that runs on local LLMs.</p>
<p align="center">
  <a href="https://pypi.org/project/satsumaestro/"><img alt="PyPI" src="https://img.shields.io/pypi/v/satsumaestro?style=flat-square" /></a>
  <a href="https://pypi.org/project/satsumaestro/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/satsumaestro?style=flat-square" /></a>
  <a href="https://github.com/KATOI-T/SATSUMAESTRO/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/pypi/l/satsumaestro?style=flat-square" /></a>
  <a href="https://github.com/KATOI-T/homebrew-tap"><img alt="Homebrew" src="https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2FKATOI-T%2Fhomebrew-tap%2Fmain%2FFormula%2Fsatsumaestro.rb&search=satsumaestro-(%5Cd%2B%5C.%5Cd%2B%5C.%5Cd%2B)&replace=%241&label=homebrew&style=flat-square" /></a>
</p>
<p align="center">
  <a href="https://github.com/KATOI-T/SATSUMAESTRO/blob/main/README.md">English</a> |
  <a href="https://github.com/KATOI-T/SATSUMAESTRO/blob/main/README.ja.md">日本語</a>
</p>

---
SATSUMAESTRO reads your code, plans, edits files and runs commands in a loop — it streams the
model's reply, calls tools, checks permissions, runs them and returns the results — until the task
is done. It is built to work well with local LLMs, and it can also use cloud LLMs.

## Contents

- [Requirements and installation](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/install.md)
- [Models and the context window](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/models.md)
- [Comparison with other tools](#comparison-with-other-tools-aider-polyglot)
- [Using the REPL](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/repl.md)
- [Servers and providers](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/providers.md)
- [Settings](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/settings.md)
- [Permissions and safety](#permissions-and-safety)
- [Contributing, security and license](#contributing-security-and-license)

## Comparison with other tools (Aider Polyglot)

Same model, same tasks, same conditions, only the harness changed: all 225 tasks of Aider Polyglot
(C++, Go, Java, JavaScript, Python and Rust). Measured by us on 2026-10-30.

![Aider Polyglot, 225 tasks with gpt-oss:120b. Tasks passed: SATSUMAESTRO 212, OpenCode 219, aider 105. Tokens per passed task: 104K, 221K and 28K. Median time per task: 73 s, 75 s and 62 s.](https://raw.githubusercontent.com/KATOI-T/SATSUMAESTRO/main/docs/images/polyglot-comparison.png)

| | SATSUMAESTRO | OpenCode 2.1.2 | aider 0.86.2 |
|---|--:|--:|--:|
| Passed (up to 2 tries) | 212 (94.2%) | 219 (97.3%) | 105 (46.7%) |
| Passed on the first try | 183 (81.3%) | 186 (82.7%) | 36 (16.0%) |
| Failed | 13 | 6 | 120 |
| Time per task, median | 73 s | 75 s | 62 s |
| Tokens per passed task | 104K | 221K | 28K |
| Round trips per task, median | 8 | 13 | 2 |

How to run it yourself is in
[CONTRIBUTING.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CONTRIBUTING.md#evaluations).

## Permissions and safety

The default permission mode is `workspace-write`: read tools and file writes inside the workspace
run without asking, while bash commands and deleting files ask first. `repl` shows a confirmation
card (`Allow this? [y=allow / n=deny / a=always allow / d=details]:`); `prompt` (non-interactive)
refuses tools that need confirmation, so it never hangs waiting for input.

You can design the permissions in one file, `.satsuma/policy.md` (Deny, Ask and Allow rules plus a
base mode). Start from
[`.satsuma/policy.md.example`](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/.satsuma/policy.md.example);
without the file, the default mode applies.
A `path` rule is matched against the path as resolved from the working directory: `./src/a.py`,
`lib/../src/a.py` and the absolute path all match a rule for `src/a.py`, links are followed, and a
path outside the working directory stays absolute. Deny and Ask rules also match the path as
written, and with letter case ignored.

**What runs without asking by default**

- Read tools: `read_file`, `glob_search`, `list_directory`, `grep_search` and `rag_search`.
- File writes inside the workspace: `write_file`, `edit_file`, `append_file` and `notebook_edit`
  (secret files and SATSUMAESTRO's own settings files still ask, see below).
- Bash commands that are provably read-only, such as `ls`, `cat`, `head`, `grep <file>`, `find`,
  `git status`, `git log` and `git diff`. These still ask (and are refused in `prompt`): writes and
  redirections (`>`), variable expansion with `$`, environment prefixes (`FOO=1 cmd`), paths outside
  the workspace (`/etc/hosts`, `~/`), secret files and recursive searches (`grep -r`, `rg`). Deny and
  Ask rules in `.satsuma/policy.md` always come first. Turn this off with
  `"permission": {"bash_auto_allow": "off"}`.
- git commands run this way get `safe.bareRepository=explicit` and `core.fsmonitor=false`, so a bare
  repository planted in the working directory is not opened implicitly.

**Secret files** (`.env`, `.env.*`, `*.pem`, `*.key`, `.ssh/` and so on): the file tools (`read_file`,
`edit_file`, `write_file`, `append_file` and `notebook_edit`) always ask before touching them, even
where reading or writing is otherwise allowed (refused in `prompt`).
`grep_search` skips them and lists the skipped files in one line, and `rag ingest` leaves them out of
the index. To allow a specific file, name its path in `## Allow` of `.satsuma/policy.md` (for
example `- read_file when path glob: .env`) or choose `a` on the card.
`"permission": {"secret_access": "deny"}` refuses instead of asking.

**SATSUMAESTRO's own settings**: writes to `.satsuma.json` and `.env` always ask, in every permission
mode and even when `## Allow` names the path, and `a` cannot remember them (refused in `prompt`).
The same holds for bash commands that write these files.

**After web or MCP content**: with `"permission": {"confirm_after_external": true}`, once
`web_fetch`, `web_search` or an MCP tool has returned content in a turn, file writes, bash commands,
MCP tools, sub-agents and further web requests ask for the rest of that turn, even when a rule, the
mode or an earlier `a` allows them (refused in `prompt`). Provably read-only bash commands and
`web_fetch` to a host in `tools.web_fetch.allowed_hosts` still run without asking. Content a
sub-agent read in the turn counts too. A sub-agent cannot ask, so one started after such content is
refused these calls. The next message starts clean. It is off by default.

**Limits of the sandbox**: bash runs with the workspace as its working directory, and redirections
are confined to the workspace. There is no OS-level isolation (namespaces, seccomp). The bash checks
are an extra layer of warnings; the real guards are the workspace jail and the permission policy.

**Keys and records**: API keys that SATSUMAESTRO reads (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`XAI_API_KEY`, `SATSUMA_EMBED_API_KEY`, `LM_API_TOKEN`, `LLAMA_API_KEY`) and names matching `*_API_KEY` are removed from the
environment of child processes (bash, hooks, LSP servers); adjust with `sandbox.env_strip` and
`sandbox.env_keep`. With `sandbox.env_mode` set to `allow-list`, child processes get only basic
names (`PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TERM`, `COLORTERM`, `LANG`, `LANGUAGE`, `LC_*`,
`TZ`, `TMPDIR`, `TMP`, `TEMP`, `XDG_*` and the Windows system ones) and the names in
`sandbox.env_keep` (such as `SSH_AUTH_SOCK` or a proxy). `config show` masks `mcp_servers.*.env`. Session records (`.satsuma/sessions/`)
are saved with these replaced by `[redacted]`: the values of the keys above, values given to
secret-like names (such as `API_KEY=…` or `password: …`), `Authorization:` headers, keys in URL
queries and key-shaped tokens (such as `sk-…` and `ghp_…`). Other secrets in tool output are saved as
they are. Set `redaction.live` to `true` to replace the same values in tool results before the model
and the screen see them, in the tool input shown on the screen (tool lines, `/expand`) and in
approval cards, and in change previews (tool arguments are then not shown while they stream). In bash commands, expansions and
shell syntax that runs, such as `$VAR` and `$(…)`, stay visible after a secret-like name, and only
the text around them is replaced. What runs is unchanged, but the model can no longer copy a key it
has read. It reads such a key as `[redacted]`, so rewriting a whole file that holds one can put
`[redacted]` in the file.

**Telemetry**: SATSUMAESTRO sends no usage data anywhere. `telemetry.enabled` (off by default) only
counts turns and tool runs in memory for `/insights`, or in a local file set with
`telemetry.jsonl_file`. Once a day, the REPL asks PyPI (or the Homebrew tap on GitHub, for a
Homebrew install) for the latest version. The request carries only the SATSUMAESTRO version in its
User-Agent. Turn it off with `update_check: false` in the settings or `SATSUMA_NO_UPDATE_CHECK=1`.

Found a vulnerability? Please report it privately, as described in [SECURITY.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/SECURITY.md).

## Contributing, security and license

- **Contributing**: see [CONTRIBUTING.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CONTRIBUTING.md) (development setup, tests and the DCO
  sign-off) and our [Code of Conduct](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CODE_OF_CONDUCT.md).
- **Security**: report vulnerabilities privately, as described in [SECURITY.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/SECURITY.md).
- **Changes**: see [CHANGELOG.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CHANGELOG.md).
- **License**: SATSUMAESTRO is licensed under the [Apache License 2.0](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/LICENSE). Notices for
  third-party material in the tests and evaluation suites are in [NOTICE](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/NOTICE).
- **Trademark**: SATSUMAESTRO is a trademark of KATO IT, LLC (application pending). See
  [TRADEMARK.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/TRADEMARK.md) for how the name may be used.
- **Official sources**: the only official repository and distribution channels are
  <https://github.com/KATOI-T/SATSUMAESTRO>, the `satsumaestro` package on PyPI
  (<https://pypi.org/project/satsumaestro/>) and the Homebrew tap `katoi-t/tap`
  (<https://github.com/KATOI-T/homebrew-tap>). Copies elsewhere are not maintained by us.

SATSUMAESTRO is not affiliated with Anthropic or OpenAI. It reads instruction files written for
other tools as they are, such as `CLAUDE.md` (Claude Code) and `AGENTS.md` (OpenAI Codex and
others), and follows some Claude Code conventions such as `<system-reminder>` tags. Other product
names are trademarks of their respective owners.
