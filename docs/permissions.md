# Permissions and safety

English | [日本語](permissions.ja.md)

The default permission mode is `workspace-write`: read tools and file writes inside the workspace
run without asking, while bash commands and deleting files ask first. `repl` shows a confirmation
card (`Allow this? [y=allow / n=deny / a=always allow / d=details]:`); `prompt` (non-interactive)
refuses tools that need confirmation, so it never hangs waiting for input. The result of a
refused call tells the model that the call needs an approval this run cannot ask for, and to
list in its reply what it could not run.

You can design the permissions in one file, `.satsuma/policy.md` (Deny, Ask and Allow rules plus a
base mode). Start from
[`.satsuma/policy.md.example`](../.satsuma/policy.md.example);
without the file, the default mode applies.
A `path` rule is matched against the path as resolved from the working directory: `./src/a.py`,
`lib/../src/a.py` and the absolute path all match a rule for `src/a.py`, links are followed, and a
path outside the working directory stays absolute. Deny and Ask rules also match the path as
written, and with letter case ignored.
Path rules for `*` or `bash` also apply to the bash commands that run without asking (below): such
a command is refused when a file or directory it opens is under a Deny rule, and asks when it is
under an Ask rule. Other bash commands are not read for paths, so stop them with a `command` rule,
and in `danger-full-access` bash runs without this check. A path rule matches the path a tool or
command names, not the files it walks: `grep_search` on a directory, and `git grep`, `git diff` or
`git log -p`, can still show the contents of files under a denied path. A bash command remembered
with `a` runs without this check, such as one remembered before you wrote a Deny rule or on a card
that showed an Ask rule; remove its line from `.satsuma/memory.md` or `~/.satsuma/memory.md` and
start the REPL again, because a running REPL keeps the commands it has remembered.

**What runs without asking by default**

- Read tools: `read_file`, `glob_search`, `list_directory`, `grep_search` and `rag_search`.
- File writes inside the workspace: `write_file`, `edit_file`, `append_file` and `notebook_edit`
  (secret files and SATSUMAESTRO's own settings files still ask, see below).
- Bash commands that are provably read-only, such as `ls`, `cat`, `head`, `grep <file>`, `find`,
  `git status`, `git log` and `git diff`. These still ask (and are refused in `prompt`): writes and
  redirections (`>`), variable expansion with `$`, environment prefixes (`FOO=1 cmd`), paths outside
  the workspace (`/etc/hosts`, `~/`), a `cd` that may not run (one with a redirection, or one after
  `&&` that a `;` or `||` follows), secret files, recursive searches (`grep -r`, `rg`), and a
  glob in the pattern of `grep` or `rg` that matches several names. A glob is checked as every
  name a shell may expand it to. Deny and Ask rules in `.satsuma/policy.md` always come first,
  including path rules for the files these commands open. Turn this off with
  `"permission": {"bash_auto_allow": "off"}`.
- git commands read as read-only this way get `safe.bareRepository=explicit` and
  `core.fsmonitor=false`, also when they run after a card for a path rule or a secret file, or
  because you remembered them with `a`, so a bare repository planted in the working directory is
  not opened implicitly.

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

**Starting SATSUMAESTRO from its bash**: the bash tool cannot start another copy of SATSUMAESTRO
(`satsumaestro`, `satsuma`, `stro` or `python -m satsumaestro`), in every permission mode, and you
cannot allow it. Commands that the bash tool runs get `SATSUMA_AGENT_PID`, the process number of
SATSUMAESTRO. While a process with that number runs, a copy started under it through a pipe, a
script, `make` or another program stops at start with exit code 2. Commands that write the name
`SATSUMA_AGENT_PID` other than to read its value, such as `unset SATSUMA_AGENT_PID`, are refused,
and so is a start of SATSUMAESTRO in the commands and the here-documents given to `ssh`, `su`,
`runuser`, `script`, `tmux`, `screen` and `watch`. Hooks, LSP servers and MCP servers do not get
the name. A copy started after the environment is cleared, such as with `env -i` or `sudo`, is not
stopped, and a command that `ssh`, `tmux` or `screen` takes from a file, such as `RemoteCommand`
in an ssh configuration file, is not read. If SATSUMAESTRO stops this way in a terminal of your
own, such as a tmux session that the bash tool started, start it from another terminal or run
`unset SATSUMA_AGENT_PID` there first.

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

Found a vulnerability? Please report it privately, as described in [SECURITY.md](../SECURITY.md).
