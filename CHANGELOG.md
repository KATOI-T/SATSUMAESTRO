# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- In a single non-interactive run (`satsumaestro prompt`), the model is told to carry out a request
  to make, set up, change or fix something on the machine it runs on, with its tools, instead of
  describing the steps: installing packages, writing outside the working directory with bash and
  starting services where the request needs them, and attempting the work before saying it cannot
  be done. A request that only asks a question is still answered in the reply. Before, such a
  request could come back as a how-to with nothing done. The permission mode and the policy decide
  as before what a command may do. The REPL is unchanged.
  ([#156](https://github.com/KATOI-T/SATSUMAESTRO/issues/156))

### Fixed

- In a run that cannot ask for approval (`satsumaestro prompt`, `satsumaestro eval`, a sub-agent), a
  model could keep sending calls that need approval. The result of a refused call said only
  `permission required but running non-interactively`, and from the second refusal in a row the
  note for failed tools told the model to fix the cause, so it tried the same operation in other
  spellings: a request to install a package took up to 49 model turns before the reply, and a run
  could end at the limit of 50 turns with no reply. The first refused call of a turn now tells
  the model that the call needs the user's approval, that this run cannot ask for it, that another
  spelling of the call is refused the same way, and that its reply should list what it could not
  run; each later one carries the number of calls refused so far. These refusals no longer count
  as failed calls. What is refused has not changed.
  ([#157](https://github.com/KATOI-T/SATSUMAESTRO/issues/157))
- A `SKILL.md` that is not valid UTF-8, such as one saved as CP932 or UTF-16, stopped the CLI from
  starting: with one such file in a skill folder (`.satsuma/skills`, `.claude/skills` or
  `~/.satsuma/skills`), `satsumaestro prompt`, the REPL and `satsumaestro doctor --probe` ended
  with a `UnicodeDecodeError` traceback, in a directory that is not trusted as well. Such a skill
  is now left out of the skill list, and the other skills are listed as before. Save the file as
  UTF-8 to have it listed.
  ([#155](https://github.com/KATOI-T/SATSUMAESTRO/issues/155))
- A `dd` that only reads, such as `dd if=data.bin bs=4 count=1 status=none` or
  `dd if=data.bin bs=1 skip=4 count=8 2>/dev/null | od -c`, asked for approval in
  `danger-full-access` with the message that it copies raw bytes to its target, and
  `satsumaestro prompt` refused it. So did any command with the text `dd if=` in it, such as
  `grep -c 'add if=' notes.txt` or `grep 'dd if=' notes.txt`, in `workspace-write` and `read-only`
  as well. The check now asks for a command that may run `dd`, `gdd`, `dcfldd` or `dc3dd`: by that
  name, also by a glob, behind `xargs`, or as a call written in a string or elsewhere in the text,
  which is a `dd` word before an operand, an expansion, a glob or a redirect, also under a name
  that ends in `dd` before `if=` or `of=`, such as `udd`. Two kinds of command are not asked. One
  holds such a call only in its text, and its programs run nothing they are given: each only shows
  it, looks a name up or changes directory, such as `echo`, `grep`, `cat`, `ls`, `command -v` or
  `cd`; they are joined only by `|`, `;`, `&&`, `||` or a newline; and there is no heredoc and no
  expansion but a plain variable. It may write the text to a file. The other plainly only reads to
  a stream: each of its commands is a `dd` or `gdd` without `of=`, or a program that only shows
  what it reads, such as `od`, `hexdump`, `head`, `cat`, `wc` or `grep`, or `printf` when its first
  argument is not an option and its format has no `%n`, no `\u` or `\U`, and no `*`, `?` or `[`, as
  `printf -v` and `%n` in bash can set a variable, such as `PATH`, that changes what a later word
  runs, the `printf` of zsh reads `\u0025` as a `%`, and a glob there may name a file called `-v`
  or `%n`; they are joined only by `|`, `;`, `&&`, `||` or a newline; no word holds a `$`, a
  backquote or a substitution; and no redirect is a heredoc or goes anywhere but an input, a copy
  of a descriptor, `/dev/null`, `/dev/stdout` or `/dev/stderr`. The two commands above now run, and
  so do `gdd if=data.bin count=1 | od -c`, the two `grep` commands and, in `danger-full-access`,
  where they asked, `grep 'dd if=' notes.txt > hits.txt` and
  `echo 'dd if=data.bin of=copy.bin count=1' > script.sh`. `dd if=data.bin of=copy.bin` still asks,
  and so does `echo 'dd if=data.bin of=copy.bin count=1' > script.sh; sh script.sh`. So now do
  `dd of=copy.bin`, `DD if=data.bin of=copy.bin`, `dcfldd of=copy.bin`,
  `udd of=copy.bin if=image.bin`, `sh -c 'dd count=1 status=none < data.bin > copy.bin'`,
  `cat ops.txt | xargs dd` and a `dd` that reads a heredoc, `dd count=1 status=none <<EOF`, which
  ran without a question in `danger-full-access`. A `dd` beside another program, a file or an
  expansion still asks, as before, such as `dd if=data.bin count=1 > copy.bin`,
  `dd if=data.bin count=1 | tee copy.bin`, `dd if="$IN" count=1`,
  `printf -v X y; dd if=data.bin count=1`, `printf '%n' PATH; dd if=data.bin count=1`,
  `printf [%]n PATH; dd if=data.bin count=1`, `printf '\u0025n' PATH; dd if=data.bin count=1` and
  `cd sub && dd count=1 < ../data.bin | od -c`, and `ls | xargs grep dd` and
  `sh -c 'dd count=1 < data.bin | wc -c > out.txt'`, which only read but may run a `dd`, now ask in
  `danger-full-access` as well. So do some commands that run no `dd` but write such a call beside a
  program that is not among those that run nothing they are given, such as `rg dd *.md`,
  `git commit -m 'dd of= now asks'` and `add of=copy.bin`. A few of these ran without a question
  in every mode and now ask in every mode: a `dd` word before a glob or a redirect in a command
  that was auto-allowed, such as `find . -name dd 2>/dev/null` or `sort dd *.txt`. In `read-only`
  every `dd` is still blocked, and so now is every `gdd`, `dcfldd` and `dc3dd`, which asked there;
  in `workspace-write` a `dd` that reads still asks, without that message; and a `dd`, `gdd`,
  `dcfldd` or `dc3dd` is never kept as a remembered approval.
  ([#160](https://github.com/KATOI-T/SATSUMAESTRO/issues/160))

## [0.5.8] - 2026-12-29

### Fixed

- The guards that refuse starting SATSUMAESTRO from inside itself, deleting the working directory
  or the state directory, and changing the state directory read a glob the way the shell may
  expand it. They read globs with Python's `fnmatch` and `glob`, which do not know the POSIX
  classes `[[:alpha:]]`, `[[=a=]]` and `[[.a.]]`, take the `^` of `[^x]` as a member, close a
  bracket at a quoted `]`, and never match `.` or `..`. So `rm -rf .?/work` and
  `cd .? && rm -rf work` got through, though sh and dash match `.?` to `..`, and with a file or
  folder of the matching name in the working directory, so did `satsumaestr[[:alpha:]] repl`,
  `python -m satsumaestr[^x] repl`, `rm -rf .satsum[[:alpha:]]` and
  `cp notes.md .satsum[[:alpha:]]/policy.md`. A command name written as a glob is now read as each
  wrapper, shell, deleter or builtin it may name, so `s[h] -c "rm -rf .."`, `e[n]v rm -rf ..`,
  `ev[a]l "satsumaestro repl"` and `s[h] -c "cp notes.md .satsuma/policy.md"` are refused as they
  are with the name written out, and so is the program of a `find -exec`, `-execdir`, `-ok` or
  `-okdir` action, as in `find .. -maxdepth 0 -exec r[m] -rf {} +`. A `rm -rf .*` in a folder
  below the working directory is refused, as sh and dash match `.*` to `..`, while `rm -rf .??*`
  still runs. A range is read as what some locale may put in it, as `/bin/sh` of macOS expands
  `.sat[A-Z]uma` to `.satsuma` under `en_US.UTF-8`: `rm -rf .sat[A-Z]uma`,
  `cp notes.md .sat[A-Z]uma/policy.md` and `R[A-_] -rf ..` are refused, and so is a narrow range of
  letters such as `rm -rf ../pr[a-c]j` in a working directory `proj`, while `rm -rf build[0-9]` and
  `rm -rf buil[a-z]` still run. After a `cd` to a glob that not every shell reads alike, the
  commands that follow are judged in the folder before it as well, as some shell fails the `cd` and
  stays, so `cd buil[^d]; find . -delete` is refused with a folder `build`. A `find` start point
  that is read in a place the command does not name, as under `-execdir`, is placed by each path
  its glob may expand to, so `find . -maxdepth 1 -name build -execdir find build/.? -delete ';'` is
  refused, as sh and dash expand `build/.?` to `build/..`. A path glob also stands for the name as
  written when a file or folder of that name is there, since the guards cannot see whether the word
  was quoted, so `rm -rf '../w[1]'` in a working directory `w[1]` is refused when a folder `w1` is
  beside it. For a write the name as written counts before anything has that name, so
  `cp notes.md '../w[1]/.satsuma/new.md'` is refused there as well. A path glob that a guard reads
  and that stands for more than 64 paths is refused as input the guards cannot read, and so is a
  command whose glob command names may name more than 64 of these commands in all, as in 65 of
  `r[m] x` in a row.
- The self-start guard reads what a runner such as `uv run`, `uvx`, `pipx run` or `poetry run`
  starts as a command of its own, so `uv run env satsumaestro repl`,
  `uv run sh -c "satsumaestro repl"` and `uv run uv run satsumaestro repl` are refused as
  `uv run satsumaestro repl` was. A name that may be a python, a runner and `hash` at once, such as
  the `??` of `?? run satsumaestro repl`, is checked as each of them. A glob after `python -m` is
  refused when it may expand to one of the names of SATSUMAESTRO or to one of them and a dot, so
  `python -m sats*cli repl` is refused and `python -m [p]ytest` is not. A variable in that word may
  close a bracket before it, so `python -m [s.$X` is refused, while `python -m pytest.$X` runs.
- The deletion and state-directory guards read the patterns of `find -name`, `-iname`, `-path` and
  `-ipath` the way `find` may: a POSIX class, `[^x]`, an equivalence class and a backslash escape
  such as `\a` now match as in `find`, so `find . -name '.satsum[[:alpha:]]' -exec rm -rf {} +`
  and `find . -path './.satsum[^x]/*' -delete` are refused, and
  `find . -name '*.md' ! -path './.satsum[[:alpha:]]/*' -delete` leaves the state directory out. A
  pattern that matches differently in another `find` or locale counts as one that may match. A
  range follows the order of each locale measured with glibc and macOS: most glibc UTF-8 locales
  put the lower-case letters before the capitals, so `[0-A]` holds the lower-case letters and
  `[A-z]` none, and macOS orders letters as a dictionary does. A Turkish locale folds `I` to a
  dotless `i` under `-iname` and `-ipath`. So `find . -name '[A-Z]*' -delete`,
  `find . -type f ! -name '[A-z]*' -delete` and
  `find . -name policy.md ! -iname 'polIcy.md' -delete` are refused. Under `-iname` and `-ipath`
  the dotted and the dotless Turkish i, the Kelvin sign and the long s may fold to `i`, `k` and
  `s`, so `find . -iname 'polİcy.md' -delete` is refused, as the `find` of macOS matches it to
  `policy.md` under `en_US.UTF-8`.
- The state-directory guard, the settings-file check and the plan folder hint look at the path
  of `write_file`, `edit_file`, `append_file` and `notebook_edit` as written, as the deletion guard
  already did for `delete_path`, since these tools do not expand globs. They read the path as a
  glob, so `write_file` to `.satsum*/policy.md` was refused, and to `.en?` asked as a settings
  file, when `.satsuma/policy.md` and `.env` were there, although the tool writes to a folder
  named `.satsum*` and a file named `.en?`.
- A read-only bash command no longer runs without asking in these cases where the shell may expand
  a word to words the check did not read. The check compares an option as it is written, so with a
  file named `-delete` in the folder the command runs in, `find . -name notes.txt -[d]elete`
  deleted `notes.txt`, with one named `-exec`, `find . -maxdepth 0 -e* touch made.txt \;` ran
  `touch`, and with one named `-o`, `sort *` wrote over a file. A word that begins with `-`, `*`,
  `?` or `[` and holds a glob now asks when that folder holds a name that begins with a dash, so
  there `ls *.md` and `find . -name '*.md'` ask as well. `uniq`, `xxd` and `hostname`, whose
  arguments the check counts, ask for any glob, as `uniq *` in a folder of two files wrote over
  the second. An option the shell may expand by braces asks, as
  `sort --{output=out.txt,stable} a.txt` wrote `out.txt`, apart from commands whose words the
  check does not read, such as `echo`. A path with braces asked before, and now does also when a
  brace stands inside the braces, as `cat {.env,b{c}}` printed `.env`. The check does not see
  quotes, so `jq '{a: 1}, {b: 2}' data.json` and `grep -E 'a{2}, b{3}' a.txt` ask as well, while
  `jq '{a: 1}' data.json`, `grep -E 'a{2}' a.txt` and `git log HEAD@{1}..HEAD@{0}` still run
  without asking. A command refused only for such a word is still reported as naming a secret
  file when it names one beside the word or by the word as written, so
  `permission.secret_access: deny` denies `cat keys/{server,x}.key`, which asked as an ordinary
  command before. A name that only the braces make, such as the `.env` of `cat {.env,x}`, is not
  read as a secret, and the command asks as an ordinary one, as before.
- `jq` no longer runs without asking when it reads its program from somewhere other than the
  command. The check looked for `env` only in the words as written, so `jq -n -f prog.jq`,
  `jq -n -L . 'include "mod"; x'`, `jq --run-tests t.txt` and, beside a file named `env`,
  `jq -n e*` printed the environment variables the command was given. `-f`, `--from-file`, `-L`,
  `--library-path` and `--run-tests` now ask, and so do a program that begins with an `include`
  or `import` directive and a glob that may expand to a name with `env`, `$ENV` or such a
  directive in it. `jq` also reads the file `.jq` of the home folder before its program, where a
  definition hides the builtin of the same name: with a `HOME` that is the working directory and
  `def keys: env;` in its `.jq`, `jq -c keys data.json` printed the variables as well. Every `jq`
  now asks, also `jq . data.json`, when the `HOME` its shell is given holds a file `.jq` and that
  folder, or the file its links lead to, is inside the working directory. A home folder outside
  it, and a folder named `.jq`, change nothing. On Windows, a home folder written as a network path
  (`\\server\share\…`) to a share other than the working directory's is not looked at, and every
  `jq` asks; a home on a drive letter is read as a local folder, also when the letter is mapped to
  a share. Every `jq` asks there as well when the environment its shell is given names no home
  folder: no `HOME`, no `HOMEDRIVE` together with `HOMEPATH`, and no `USERPROFILE`.
- The auto-allow check reads `CDPATH` and `PWD` from the environment the command is given, not
  from the one the session runs in. A `cd` asks when `CDPATH` is set, so with `CDPATH` exported,
  `cd sub && ls` asked also under `sandbox.env_mode: allow-list` and with `CDPATH` in
  `sandbox.env_strip`, where the command gets no `CDPATH`. It now runs without asking.
- Path rules in `.satsuma/policy.md` now apply to the bash commands that run without asking. With
  `- * when path glob:secrets/**` under Deny, `read_file secrets/x.txt` was refused, but
  `cat secrets/x.txt`, `head -n 1 secrets/x.txt`, `cat secrets/*` and `cd secrets && cat x.txt`
  ran with no card in `read-only` and `workspace-write`. Such a command is now refused when a file
  or directory it opens is under a Deny rule, and asks, with the rule on the card, when it is under
  an Ask rule. Other bash commands are not read for paths, so stop them with a `command` rule, and
  in `danger-full-access` bash runs without this check, so there `cat secrets/x.txt` still runs. A
  rule for `*` or `bash` applies, and a rule for `read_file` alone still applies
  only to `read_file`. The file `grep` and `rg` read patterns from with `-f` is matched, and the
  pattern itself, given first or with `-e`, is not, nor is the program of `jq` in a command whose
  options the check knows. A glob in a value of `--arg`, `--argjson`, `--slurpfile`, `--rawfile`
  or `--indent` written before the program may become two words, and `jq` then takes one of them
  as its program and the word after as a file, so that word is matched as well: beside files named
  `a` and `values`, `jq -c --arg k [av]* .items` is refused under a Deny rule on `.items`. The
  paths in a git command are matched where git reads them: in the directory its `-C` options lead
  to, and for `HEAD:path`, `:path` and `:(top)path` at the top of the repository, also when that
  top is above the working directory: with the working directory at `repo/sub`,
  `git show HEAD:blocked.txt` is refused under a Deny rule on `**/blocked.txt`, and a glob in such
  a path asks. After `HEAD:` or `:`, a path that begins with `./` or `../` is read from the
  directory git is in, so
  `cd docs && git show HEAD:./secrets/x.txt` is held against a rule on `docs/secrets/x.txt`, and
  `cd docs && git show HEAD:secrets/x.txt` against one on `secrets/x.txt`. A glob among the paths
  is expanded where the shell runs and its names are read where git is: with `x.txt` in the
  working directory, `git -C secrets diff -- *.txt` is refused under a Deny rule on
  `secrets/x.txt`. A git read keeps
  `safe.bareRepository=explicit` and `core.fsmonitor=false` when it runs after such a card or after
  a secret-file card, and when it was remembered with `a`.
  Path rules are still matched against the paths a tool or command names, not the files it walks,
  such as `grep_search` on a directory or `git diff`, and a command remembered with `a` still runs
  without the check until its line is removed from `memory.md` and the REPL is started again. The
  card also keeps the note on a secret file when the command check adds its own warning, such as
  the one on `../`.
- A read-only bash command no longer runs without asking after a `cd` the shell may not make. The
  check followed every `cd`, but the shell skips a `cd` whose redirection fails and a `cd` after
  `&&` when the command before it fails, and runs the commands after `;` or `||` where it was, so
  `cd a/b < missing; cd ..; cat notes.txt` read a file outside the working directory with no card.
  A `cd` with a redirection, `> /dev/null` included, now asks, and so does a `cd` after another
  command and `&&` when a command after `;` or `||` follows it. `cd docs && cat x.txt` and
  `ls && cd docs && cat x.txt` still run without asking. `date -r` and `date --reference`, which
  print when a file was changed, now ask, and so does a git command whose `-C` directories, taken
  one after another, lead out of the working directory, or whose `-C` names a file or nothing,
  where git stops with an error. A glob at a `-C` asks unless it matches one directory, and
  always after a `-C` that leads elsewhere, since git takes a second name as its
  subcommand: beside a folder `a` and a file named `clean`, `git -C [ac]* show -fdx .` ran
  `git -C a clean show -fdx .` and removed the untracked files of `a`, with no card.
- A read-only bash command no longer runs without asking when `git reflog` changes the record it
  shows. The check refused the words `expire` and `delete` and took every other `git reflog` for a
  read, so `git reflog drop --all`, a subcommand the check did not know, emptied the record with no
  card in `read-only` and `workspace-write`, and so did `git reflog [e]* --expire=now --all`
  beside a file named `expire`, which the shell makes `git reflog expire --expire=now --all`.
  `git reflog` now runs without asking only when its first word is `show`, `list`, `exists`, an
  option, or a word no subcommand can be named, such as `HEAD`, `HEAD@{1}`, `origin/main` and
  `refs/heads/main`. `expire`, `delete`, `drop` and `write` ask wherever they stand, also as a glob
  that may become one of them, and so does a glob as the first word. A first word of lower-case
  letters, digits and hyphens may be a subcommand the check does not know, so `git reflog main`
  now asks, while `git reflog show main` runs.
- A read-only bash command no longer reads a secret file or a file outside the working directory
  without asking when `grep` or `rg` takes its patterns from a file written in a group of options.
  In `grep -if.env notes.txt` and `grep -hf/etc/hosts notes.txt` the check took the file to be
  `f.env` and `f/etc/hosts`, so grep read the patterns from a secret file or from a file outside
  the working directory, with no card, and showed the lines of `notes.txt` they matched. The
  options of `grep` and `rg` are now read the way grep and rg read them, and the file is checked
  as any file they open: a secret file or a file outside the working directory asks, and an
  ordinary file in the working directory, as in `grep -iflist.txt notes.txt`, still runs
  without asking.
- A read-only bash command no longer runs without asking when `rg` searches a directory. The check
  let `rg` run when it named the files to search, but it took the first word after the options to
  be the pattern also after `-e` or `-f`, and did not know `-d`, `--engine` and some other options
  that take a value, so `rg -e x . notes.txt` and `rg -d 9 notes.txt` searched the whole working
  directory and showed the lines of secret files such as `server.key` and of files under a Deny
  rule, with no card. The options of `rg` are now read the way rg reads them, an option rg does
  not take asks, `--files` counts only when no later `-l`, `-c` or `--json` makes rg search
  again, and `rg -f=FILE` reads `FILE`.
- A read-only bash command no longer runs without asking when a glob in the pattern of `grep` or
  `rg`, or in the value of one of their options, matches several names. The shell makes such a
  glob several words, and grep and rg take the names after the first as files and directories to
  search, so with `box/a.txt` and the directory `box/sub` in the working directory,
  `rg -v box/* notes.txt` searched `box/sub` and showed the lines of the secret file
  `box/sub/server.key` in it, with no card. Such a glob now asks, also when it is quoted. A glob
  that matches one name or none stays one word, and the command is checked as before:
  `grep -c -e no* notes.txt` still runs without asking, `grep -c -e .e* notes.txt` asks as naming
  a secret file where `.e*` matches only `.env`, and the one file a glob after `-f` names is held
  against the path rules.
- A read-only bash command no longer runs without asking when the shell expands a glob to names the
  check did not see. The check expanded globs with Python's glob, which does not know the classes
  `[[:alpha:]]`, `[[=n=]]` and `[[.n.]]`, takes the `^` of `[^x]` as a member, reads a quoted `]`,
  `!` or `-` in a bracket otherwise than the shell, and never gives `.` or `..`, while sh and dash
  match `.?` and `.*` to `..`. So `cat .e[[:alpha:]]v` and `cat .[^x]nv` showed the secret file
  `.env`, and `head .?/notes.txt` and `ls .?` showed a file in the directory above the working
  directory and the list of that directory, with no card. Every name a shell may give such a glob
  is now checked as a path and held against the path rules: a secret file or a path outside the
  working directory among them asks, and where `lock` holds `a.txt` and `b.txt`,
  `cat lock/[^a].txt` still runs without asking and is refused under a Deny rule on `lock/b.txt`.
  The pattern of `grep` and `rg` and the program of `jq` are words the command does not open, and
  the shell leaves such a word one word while a glob in it gives one name at most, so there the
  one name is only checked for a secret file: `jq '.[0].items[1]' data.json` and
  `jq '[.[] | .name]' data.json` still run without asking. Where the brackets may fit two or more
  names, the command opens the names after the first as files, so `grep` and `rg` ask, and `jq`
  asks when one of the names is a secret file or outside the working directory, as
  `jq '.[0].items[1]' data.json` does beside a file `.x`, where `..` fits as well. A range is
  read as what some locale may put in it: under `en_US.UTF-8`, `/bin/sh` of macOS expands
  `.e[A-Z]v` to `.env`, so `cat .e[A-Z]v` showed that file with no card and is now checked as the
  secret file. Globs such as `*.txt`, `lock/[ab].txt` and `.??*` are read as before.

## [0.5.7] - 2026-12-21

### Fixed

- The bash tool can no longer start another copy of SATSUMAESTRO through a pipe, a script file,
  `watch`, `su -c`, `ssh` or another program such as `python -c`. Commands that the bash tool runs
  now get `SATSUMA_AGENT_PID`, and SATSUMAESTRO stops at start with exit code 2 while the
  SATSUMAESTRO named there runs. Commands that write the name `SATSUMA_AGENT_PID` other than to
  read its value are refused, and so is a start of SATSUMAESTRO in the commands and the
  here-documents given to `ssh`, `su`, `runuser`, `script`, `tmux`, `screen` and `watch`.
  ([#136](https://github.com/KATOI-T/SATSUMAESTRO/issues/136))
- The guard that keeps `.satsuma/` from being changed now checks each line of a bash command. A
  write on a later line, such as `cp a .satsuma/policy.md` after a line with `echo hi`, was taken
  as part of a read-only first line and not refused, and a write to `.env` on a later line was not
  held for confirmation. A command that names `.satsuma/` and has a newline inside quotes or a
  line ending in `\` is now refused as well.
  ([#84](https://github.com/KATOI-T/SATSUMAESTRO/issues/84))
- A read-only bash command no longer runs without asking when it can run another command or open
  files the check did not see. `arch` with arguments, which on macOS runs the command written
  after it, now asks. So do `sort`, `wc` and `du` with `--files0-from`, `find -files0-from`,
  `file -f` and `--files-from`, and `md5sum`, `sha1sum`, `sha256sum` and `shasum` with `-c` or
  `--check`, which open the files named in another file. `arch` alone still runs without asking.
  A command refused only for such an option, or for one refused before such as `sort -o`, is
  still reported as naming a secret file when it names one, so `permission.secret_access: deny`
  denies it. As before, a command line that needs confirmation for another reason, such as a part
  given by its path (`cat server.key; /bin/ls`) or a part that is not read-only, is confirmed as
  an ordinary command, and a write option that names `.env`, such as `sort -o out .env`, asks as
  a write to SATSUMAESTRO's own settings.
- The deletion, state-directory and self-invocation guards read the command that `arch` runs, so
  `arch -arm64 rm -rf ..` and `arch -c -arm64 stro repl` are refused as they are without `arch`.
  Read-only mode stops a write that `arch` runs, and `a` does not remember a command run through
  `arch` when it would not remember the command inside. The state-directory guard checks `arch`
  with `-e`, which hands the command an environment variable, as it checks a command with an
  assignment before it: `arch -arm64 -e X=1 cat .satsuma/policy.md` is refused as
  `X=1 cat .satsuma/policy.md` is. `arch` that runs a command with no architecture option such
  as `-arm64`, or with only `-32`, which adds none on Apple silicon, is refused, because
  `ARCHPREFERENCE` or an archSettings file can make it run another program than the one written.

### Security

- For development only, `uv.lock` moves filelock from 4.2.8 to 4.5.3, which fixes the advisories
  Dependabot reported. filelock comes in through pre-commit and virtualenv, so the package and the
  Homebrew formula do not change.

## [0.5.6] - 2026-12-14

### Fixed

- In plan mode, a new request that reads like an approval, such as "Implement a login page" after
  going back to plan mode, is planned again instead of approving and running the plan file left
  from earlier work. A typed approval now approves a plan only while it waits for your answer: the
  last turn showed the plan for approval or wrote it, ended normally, and the mode has not changed
  since. Typing "Go ahead" right after declining the plan still approves it. When no plan waits,
  the request goes to the model in plan mode like any other request.
  ([#105](https://github.com/KATOI-T/SATSUMAESTRO/issues/105))
- In plan mode, the reminder that asks the model to call `exit_plan_mode` after it wrote the plan
  file now counts each call by the tool that ran and the input after the `pre_tool_use` hooks. A
  plan written under a name that SATSUMAESTRO corrects, such as `writeFile`, or moved onto the plan
  file by a hook, now gets the reminder, so the turn no longer ends without showing the plan. After
  you decline the approval card shown through `exitPlanMode`, the model is no longer asked to call
  `exit_plan_mode` again.
  ([#130](https://github.com/KATOI-T/SATSUMAESTRO/issues/130))

## [0.5.5.2] - 2026-12-10

### Fixed

- A session that cannot be saved no longer stops a command or a turn. In a folder SATSUMAESTRO
  cannot write to, such as `C:\Windows\System32` without administrator rights or a read-only
  folder, `/provider` ended with "The command failed: [WinError 5] Access is denied" after it had
  switched the provider, without fitting the context window to the model or saving the choice,
  and a message, a mode change with Shift+Tab and `satsumaestro prompt` failed with the same
  error. Now the REPL says once that the session cannot be saved, with the path and the reason,
  and keeps working; `satsumaestro prompt` says it on stderr. That conversation cannot be resumed
  after you quit. The session is saved again as soon as a save works.
- Answering `y` to the trust question no longer ends with a traceback when the record of trusted
  directories (`~/.satsuma/trusted.json`) cannot be written: the directory is trusted for that
  run, and the question comes again next time. `satsumaestro trust add` and `trust remove` stop
  with the reason instead of a traceback.
- A settings file that exists but cannot be read no longer ends with a traceback. When
  `~/.satsuma/settings.json`, `.satsuma.json`, `.satsuma/settings.json`,
  `.satsuma/settings.local.json` or `.env` has no read permission, is in a folder that cannot be
  opened, or is not UTF-8 text (a file written with `>` in Windows PowerShell 5.1 is UTF-16),
  `repl`, `prompt`, `doctor`, `config`, `mcp` and `rag` stop with the file and the reason, as they
  do for invalid JSON. On Python 3.14, a `.satsuma` folder that cannot be opened was taken as no
  settings without a word; it stops in the same way now. In the REPL, a turn still starts when the
  settings can no longer be read after start-up.

## [0.5.5.1] - 2026-12-08

### Added

- `satsumaestro install-launcher` for Windows with Smart App Control on, which blocks the
  `satsumaestro.exe`, `satsuma.exe` and `stro.exe` launchers that `uv tool install` writes because
  they are not signed. It writes `satsumaestro.cmd`, `satsuma.cmd` and `stro.cmd`, which run the
  tool environment's Python with `-m satsumaestro`, to `%LOCALAPPDATA%\satsumaestro\bin`, and puts
  that folder first on the user `PATH`. Run it once with
  `& "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro install-launcher`; `--remove`
  takes the launchers and the `PATH` entry away. See "Smart App Control" in `docs/install.md`.
  ([#121](https://github.com/KATOI-T/SATSUMAESTRO/issues/121))
- On Windows, `satsumaestro doctor` shows the Smart App Control state (`smart app control`), the
  file each command starts and whether it is signed (`launcher`), and whether the Python is signed
  (`python`), with what to do when one of them would be blocked.

## [0.5.5] - 2026-12-07

### Added

- SATSUMAESTRO runs natively on Windows 10 and 11 (x64). Until now it stopped at startup on Windows
  and pointed to WSL2. The bash tool and hooks run commands in Git Bash from Git for Windows, found
  next to `git.exe` on `PATH`, in the registry or in the default install places, or set with
  `SATSUMA_GIT_BASH_PATH`. A command runs with every process it starts in one Job Object, so a
  timeout or Ctrl+C stops all of them. The file tools accept the paths Git Bash prints
  (`/c/Users/...`) and refuse names that Windows reads as something else, such as `a.txt:s`, `NUL`
  and `a.txt.`. The permission checks read command names, paths, `..` and the links under `/proc`
  the way Git Bash does. A command whose name is on a list of Windows commands that run another
  shell (`cmd`, `powershell`, `wsl` and others) or change system state (`reg`, `taskkill`, `attrib`
  and others) asks every time, also in `danger-full-access`, and does not run in `read-only` mode.
  The model is told that commands run in Git Bash. `satsumaestro update` shows the upgrade command
  on Windows and asks you to quit every SATSUMAESTRO before running it. Commands do not run in
  PowerShell, cmd or WSL. See "Windows" in `docs/install.md`.
- `satsumaestro doctor` shows the shell that runs commands (`shell`) and the hooks that are set
  (`hooks`). When hooks are set and no shell can run them, the REPL says so when it starts.

### Changed

- The README is now a short overview: the benchmark, installing, a quick start and the two modes.
  The rest moved, unchanged, to English and Japanese pages under `docs/`.
- A PreToolUse hook that cannot start, for example because its shell or working directory is
  missing, denies the tool call and tells the model why. Before, the hook was skipped and the call
  went ahead.
- bash, hooks, language servers, the git commands for the system prompt, workers and eval agents
  start and stop their child processes in one place. On macOS and Linux the commands run with the
  same arguments and are stopped the same way as before.

### Fixed

- An `isolate_network` of `false` in a bash call no longer lifts the network isolation turned on
  with `sandbox.isolate_network: true`. A value in a call can only tighten the isolation: with the
  setting on, every command runs with the proxy variables pointed at a dead end, whatever the call
  asks for; with the setting off, a call asking for `true` still turns it on for that command.
  Before, the model could clear the setting the user had turned on with one tool argument.
  `filesystem_mode` and `allowed_mounts` are unchanged: they pass diagnostic variables to the child
  process and do not restrict anything by themselves.
  ([#99](https://github.com/KATOI-T/SATSUMAESTRO/issues/99))
- A turn no longer ends as a request the server truncated after a tool call with malformed JSON
  arguments is retried. The hint that asks for valid JSON now rides on the last tool result of the
  resent request instead of a new `user` message, so a chat template that renders no thinking
  before the last `user` message (gpt-oss on Ollama) keeps the thinking of the turn. A resent reply
  is judged only against what the request itself must contain, and its measurement no longer
  decides how much the next request must hold, which also covers a `provider.roles.repair` model
  that counts the same request differently. The hint also says that the last reply was rejected,
  rather than reading as if the call whose result is shown had been the rejected one.
  ([#100](https://github.com/KATOI-T/SATSUMAESTRO/issues/100))
- The summary a compaction writes, a subagent and the automatic task split follow the model the
  session is on now, so `/model` and `--resume` no longer leave them on the model chosen at
  startup. On a machine that holds one model at a time, that cost two model loads for every
  compaction, child and split, while the conversation itself ran on the model switched to. A model
  named in `provider.roles.summarize`, `.subagent` or `.decompose` still pins that role to its own
  model, and the parallelism measured for the task split is now kept per model.
  ([#104](https://github.com/KATOI-T/SATSUMAESTRO/issues/104))
- `edit_file`, `write_file`, `append_file`, `notebook_edit` and language-server formatting no longer
  replace a file that is not writable, and tell the model to tell the user instead of changing its
  permissions. Before, the file was replaced anyway, because it is written as a new file that is
  moved over the old one.
- `edit_file`, `append_file`, `write_file`, `notebook_edit` and language-server formatting write an
  existing file back with its own line endings, UTF-8 BOM and permission bits. Before, CRLF became
  LF, the BOM was dropped and an executable file lost its `x` bits. A file is written with CRLF only
  when every line ending in it is CRLF, and the new text is brought to that style first; a new file,
  or one with no line ending, is written as given. `read_file` and `grep_search` show a CRLF file with
  LF and without the BOM.
  ([#89](https://github.com/KATOI-T/SATSUMAESTRO/issues/89))
- Files, settings and records are rewritten through a temporary file with a new random name in the
  same directory, created only when nothing has that name, and readable only by the owner until the
  old permission bits are copied to it. Before, the temporary file was `.<name>.tmp`: a file already
  there was written over and moved onto the file being written, and a settings file with mode `0600`
  became `0644`.
- A bash command that reads a secret file is treated as one even when the path check refuses
  another word in it, such as a path outside the workspace: the confirmation card carries the
  "secret file" warning, and `permission.secret_access: deny` refuses the command. Before, a command
  such as `cat ../notes .env` was confirmed as an ordinary command. A command that needs
  confirmation for another reason, such as a program given by its path (`/bin/cat .env`) or a
  command that is not read-only, is still confirmed as an ordinary command.
- A `.satsuma` directory left in the home directory no longer makes the home directory the workspace
  root when `SATSUMA_CONFIG_HOME` points somewhere else. Before, in a directory under home that is
  not in a git repository, the instruction files of the home directory were read as the project's.
- The deletion and state-directory guards follow `cd` the way the shell does after it entered a
  directory through a symbolic link: `cd ..` goes back over the name the shell came by, not to the
  parent of the directory the link points to. Before, a command such as
  `cd /bin && cd .. && rm -rf home/me/project` on a system where `/bin` is a link, or
  `cd /proc/self/cwd && cd .. && rm -rf root/home/me/project`, was judged in the wrong directory and
  was not refused when it deleted the working directory or wrote to `.satsuma/`. The commands that
  follow are judged in both places, because `cd -P` and `set -P` still go to the parent of the
  link's destination. A shell that starts under a linked name given by `PWD` is followed the same
  way.
- A read-only bash command runs without asking only when each `cd` in it ends where the commands
  after it are checked. bash's `cd` takes `..` off the name it reached a directory by, not off the
  place a symbolic link leads to, so after `cd link`, where `link` leads to a deeper directory in
  the working directory, `cd ../..` could leave the working directory while the check followed the
  link and still read the next commands inside it. Such a `cd` now asks, and so does a `cd` that
  bash does not make: one with a name before `..` that is not a directory, or one into a directory
  that cannot be entered. The shell starts from the name in `PWD` when that names the working
  directory. `cd -P` is followed through links as before, but only when `-P` comes before the
  directory: the shell does not read an option written after it, so `cd link -P` asks.
- A tool argument that takes a list or an object and arrives as a string is read as JSON before the
  call runs, and the quotes around its keys are filled in when that is what makes it unreadable.
  `todo_write` failed with `Input should be a valid list` for its `todos` when a model dropped the
  quotes around the keys it wrote. The screen, the hooks, the permission check and the tool see the
  value that was read, and the call kept in the conversation stays as the model wrote it. A string
  that still cannot be read fails that one call with a message that says what arrived (an empty
  string, plain text, a value of another shape, or JSON inside a string) and where the JSON breaks.
  One that is nested too deeply, holds a number with too many digits or carries an unpaired
  surrogate escape fails with that reason instead of ending the turn.
  ([#107](https://github.com/KATOI-T/SATSUMAESTRO/issues/107))

## [0.5.4] - 2026-11-30

### Added

- When a newer version is out, the REPL says so in one line when it starts, with the command to
  upgrade. It asks PyPI, or the Homebrew tap for a Homebrew install, at most once a day in the
  background, and shows the answer at the next start. Nothing is checked for `satsumaestro prompt`,
  for an editable install or when the output is not a terminal. `update_check: false` in the
  settings or `SATSUMA_NO_UPDATE_CHECK=1` turns it off.
  ([#21](https://github.com/KATOI-T/SATSUMAESTRO/issues/21))
- `satsumaestro update` (also `satsuma update` and `stro update`) finds how SATSUMAESTRO was
  installed (Homebrew, `uv tool` or pipx), shows the installed and the latest version with the
  upgrade command for that install, and runs it after asking. `-y` skips the question. For other
  installs it prints the command and runs nothing. In the REPL, `/update` shows the versions and
  the command to run after leaving the REPL.
  ([#53](https://github.com/KATOI-T/SATSUMAESTRO/issues/53))
- In a terminal, the REPL reads each request in an input box between two rules, with a hint line
  under it that shows the mode and the model. Enter sends and Shift+Enter starts a new line: while
  the box is open, the REPL asks the terminal to send Shift+Enter apart from Enter (the kitty
  keyboard protocol), and takes the request back when the box closes. A multi-line paste is one
  request, and a sent request stays on the screen as `> text`.
  ([#69](https://github.com/KATOI-T/SATSUMAESTRO/issues/69))
- Replies flow onto the screen a sentence at a time, each over 0.2 seconds, and a sentence still
  being written is not shown. `display.text` chooses this (`stream`, the default), whole blocks
  (`block`), the earlier redrawing of what has arrived (`live`) or nothing until a tool runs or the
  turn ends (`full`), with `display.stream_sentence_s` and `display.reveal_after_s` for the timing.
  ([#70](https://github.com/KATOI-T/SATSUMAESTRO/issues/70))
- In the REPL, a successful bash command with four or more lines of output is folded into its done
  line with the line count, and `/expand [n]` shows one of the last 20 in full.
  `display.tool_output: "full"` keeps showing every output. With `redaction.live`, `/expand` shows the
  redacted command and output.
  ([#70](https://github.com/KATOI-T/SATSUMAESTRO/issues/70))
- When the terminal width changes while the input box is open, the REPL redraws the output and the
  input box at the new width, so rules and earlier output no longer break into pieces. A change during
  a turn is redrawn before the next input box.
  ([#70](https://github.com/KATOI-T/SATSUMAESTRO/issues/70))
- `/version` and `/cwd` show the version and the working directory, which the startup screen no
  longer shows.
  ([#71](https://github.com/KATOI-T/SATSUMAESTRO/issues/71))

### Changed

- The REPL shows the mode on the hint line under the input box (`plan`, `code`, or `code:read-only`
  when the permission is not the default) instead of as the `[code] satsuma>` prefix, which is now
  kept only for a pipe or a dumb terminal. The `/` suggestions take the place of the hint line while
  they are open.
  ([#69](https://github.com/KATOI-T/SATSUMAESTRO/issues/69))
- Tools are shown as one line, `⏺ Action(target)`, with the result after `⎿` under it, and the status
  at the bottom is one line with the elapsed time. The token counts and the time of the whole turn go
  in the summary at the end of the turn. Reply blocks start with `⏺` too, and blocks are spaced as in
  one Markdown document.
  ([#70](https://github.com/KATOI-T/SATSUMAESTRO/issues/70))
- Diffs show line numbers and three lines around each change, with green and red backgrounds and the
  changed words highlighted. Replies draw headings left-aligned, code blocks without a background and
  quotes with `▎`.
  ([#70](https://github.com/KATOI-T/SATSUMAESTRO/issues/70))
- The lowest supported prompt_toolkit is now 3.0.31.
  ([#70](https://github.com/KATOI-T/SATSUMAESTRO/issues/70))
- The startup screen is lower and fits the terminal. The art leaves out the smoke and is chosen by the
  width and the height: the large art and letters, a half-size braille art with the name in spaced
  letters, or the name alone, drawn again when the width changes (before, a terminal under 60 columns
  showed no art). A one-line key guide replaces the `SATSUMAESTRO REPL —` line and the working
  directory, and the update notice sits under it.
  ([#71](https://github.com/KATOI-T/SATSUMAESTRO/issues/71))

### Fixed

- Ctrl-C during a turn in the REPL stops only that turn and returns to the prompt, as the README
  says. Before, it closed the REPL. Tool calls the stopped turn left without a result are saved with
  an "interrupted" result, so the next request is accepted. Ctrl-C at a question, such as a
  permission card or the plan approval, now answers no at once instead of waiting for Enter.
  ([#67](https://github.com/KATOI-T/SATSUMAESTRO/issues/67))
- Writing `.GIT/config` or `.SATSUMA/policy.md` is treated as writing under `.git` or the state
  directory. On a file system that ignores letter case (the macOS default) these names open the same
  files, but the checks compared the names exactly and let them pass. A link that leads into `.git`
  is caught too, and so is a write into the directory that `.git` points to when `.git` is a link or
  a `gitdir:` file (`git init --separate-git-dir`). When `.satsuma` or `~/.satsuma` is a link, the
  directory it points to is guarded as the state directory under its own name as well.
- A `path` rule in `.satsuma/policy.md` is matched against the path as resolved from the working
  directory. Before, it was matched against the path as written, so a Deny or Ask rule for
  `secrets/*` missed `./secrets/key.txt`, `docs/../secrets/key.txt`, the absolute path and
  `SECRETS/key.txt`, and an Allow rule for `docs/*` matched `docs/../.env`. Deny and Ask rules also
  match the path as written, and with letter case ignored. A path remembered with `a` is kept in the
  resolved form, so it covers the same file written another way. An Allow rule, or a path remembered
  before this change, that starts with `./` or is an absolute path inside the working directory no
  longer matches, so the tool asks again: write the rule relative to the working directory.
- The git commands that collect the git state for the system prompt no longer run the commands the
  repository's config names (`core.fsmonitor`, `diff.external`, a `textconv` filter and a `clean`
  filter). Filters from your own git config, such as Git LFS, still run.
- The deletion guard looks behind `env`, `timeout`, `nice`, `command`, `time`, `exec` and `stdbuf`
  and skips their options, also env's `-a` and an abbreviated long option such as `--sig` (for
  `sudo` too), so `timeout 5 rm -rf ..` is refused like `rm -rf ..`, and `env -C dir` is read like
  `cd dir`. Options before the starting points of `find` (`-L`, `-H`, `-O3`, `-D`, `-x`, `-f path`
  and others) no longer hide them: `find -L / -delete` was read as a `find` in the working
  directory. A `find` that deletes (`-delete`, or `rm` run by `-exec`, `-execdir`, `-ok` or
  `-okdir`, with or without `env` in front) is now refused when its expression can reach the state
  directory (`.satsuma` or `~/.satsuma`) under a starting point, as `find . -name '*.md' -delete`
  does. Before, only the starting points were checked. The paths written after that `rm`, as in
  `-exec rm -rf / \;`, are checked too. `-prune` does not keep `-delete` out of a directory, because
  `-delete` turns on `-depth`; leave the state directory out with `! -path './.satsuma*'` instead.
  ([#78](https://github.com/KATOI-T/SATSUMAESTRO/issues/78))
- The guard that keeps the state directory from being changed reads the `find` expression too. A
  command that `-exec`, `-execdir`, `-ok` or `-okdir` runs and that is not read-only, such as
  `sed -i`, is refused when the expression can reach `.satsuma` or `~/.satsuma` under a starting
  point: before, `find . -name '*.md' -exec sed -i …` changed `.satsuma/policy.md`. The patterns of
  `-name`, `-path` and the like are no longer taken as paths, so a `find` that leaves the state
  directory out, such as `-not -path './.satsuma/*'`, can run.
  ([#76](https://github.com/KATOI-T/SATSUMAESTRO/issues/76))
- The guards that refuse deleting protected paths, changing the state directory and starting
  SATSUMAESTRO from inside itself read a bash command the way the shell does. A quoted or escaped
  `;`, `(` or `|` stays part of its word, a `$'…'` string is decoded as bash decodes it and `$"…"`
  is read as a double-quoted string, a newline separates commands, and the commands inside `if`,
  `while`, `until`, `for`, `case`, `{ … }` and `!` are read. So are command substitutions in
  backquotes or inside double quotes, the commands that `sh -c`, `bash -c` and the other shells,
  `eval`, `xargs` and `find -exec` run, every heredoc and here-string given to a shell, the value of
  an `alias`, the words that `env -S` splits by env's own rules, and words built by unquoted braces
  such as `{a,b}` or `{1..3}`, which close where bash closes them. A function's body is read where
  it is defined and again where the function is called. Command names are compared without letter
  case, since on a file system that ignores it (the macOS default) `RM` runs `rm`. A `cd` moves the
  commands after it only in the shell that runs it: not after the `( … )` or the command
  substitution it is in, and not when a wrapper such as `env` or `nice` runs it as another process,
  while a `cd` run by `eval` or by a called function does move them. When the `cd` or `eval` may not
  run (after `&&` or `||`, or inside `if`, a loop, `case` or a function body), or the `cd` names a
  directory that does not exist, the commands after it are checked in each directory the shell may
  be in, and so are those after a function call. Where that directory cannot be told from the
  command (under `find -execdir` or `-okdir`, and after `cd -`, a `cd` to a variable or through
  `CDPATH`, `pushd` or `popd`), a relative path that names the state directory is refused, and so is
  a relative deletion target that is `.` or climbs with `..`. The command substitutions in a heredoc
  are read as running before the command that reads the heredoc. When a later line has an unclosed
  quote, the lines before it are read, as the shell runs them before it stops. A command whose
  braces expand to more than 1024 words, whose commands nest more than eight levels deep, that may
  leave the shell in more than 16 directories, or that would take too long to read, is refused as
  input the guards cannot read. An assignment whose value contains `/`, as in `PATH=/usr/bin cmd`,
  is stepped over, and the check against starting SATSUMAESTRO looks behind `timeout`, `env`, `nice`
  and the other wrappers that the deletion guard skips, but not behind `command -v` or `command -V`,
  which only look a name up. That check also refuses a command whose name the shell builds from a
  variable or a glob, such as `$X` or `st?o`, since it cannot tell which program that starts, and a
  `hash -p` that gives SATSUMAESTRO another name. The arguments of a `find` action are read up to
  the `;`, or the `+` after `{}`, that ends it, and an action is looked for only where the
  expression expects one: when the argument of a test such as `-name` is itself a word such as
  `-exec`, both readings are checked. The words after `for x in`, `case` patterns, the name in a
  function definition, quoted text and the text of a heredoc given to a command other than a shell
  are not taken for commands. Read-only mode and the check on what `a` can remember use the same
  reading, with names compared as written, so they also see the commands inside `if`, `{ … }` and
  the like.
- The guard that keeps the state directory from being changed checks the paths inside command
  substitutions, inside the scripts that shells run and inside the commands that `find -exec`,
  `-execdir`, `-ok` and `-okdir` run. Under `-execdir` and `-okdir` a relative path is read from
  each found file's directory, so one that names the state directory is refused. The guard no longer
  takes the text of a here-string or a heredoc delimiter for a path, so
  `grep x <<< .satsuma/policy.md` can run.

## [0.5.3] - 2026-11-22

### Added

- On `openai`, `anthropic` and `xai`, `/model` alone lists the models tested with SATSUMAESTRO and
  marks the current one, so you can pick one. While you type, they are suggested after `/model `
  and after `/provider <name> `.
  `satsumaestro models` shows them after the shorthands. Other model IDs work as before; the
  list only decides what is offered. Code that embeds SATSUMAESTRO gets the same list from
  `list_models()` on a cloud endpoint, from `ModelNeededError.models`, and from
  `recommended_models()` in `satsumaestro.providers`. The models are those listed under "Checked
  models" in 0.5.1, without the ones the providers deprecated, `gpt-6-astra` and `gpt-6.1-sol`,
  which cannot call tools over Chat Completions, and `chat-latest`, whose name does not fix the
  model it uses.
  ([#26](https://github.com/KATOI-T/SATSUMAESTRO/issues/26))
- The REPL checks the API keys for `openai`, `anthropic` and `xai` in the background when it
  starts, with a request that spends no tokens (`GET /v1/models`, or `GET /v1/api-key` on xAI).
  `/provider` and its suggestions mark rejected keys as invalid in red.
  `satsumaestro doctor --probe` checks the key on its `api key` line.
  `satsumaestro prompt` and switching with `/provider` do not check.
  ([#56](https://github.com/KATOI-T/SATSUMAESTRO/issues/56))

### Changed

- `/provider <name>` without a model lists the models there after switching and marks the one in
  use, as `/model` alone does. When it cannot tell which model to use, it switches without one
  instead of stopping; choose one with `/model`. Code that calls `switch_provider()` gets this
  with `model_required=False`; by default it still raises `ModelNeededError`.
  ([#26](https://github.com/KATOI-T/SATSUMAESTRO/issues/26))
- While you type `/provider ollama `, `/provider lmstudio ` or `/provider llamacpp `, the models on
  that server are suggested, as they are after `/model `. `models_for()` in
  `satsumaestro.engine.provider_switch` gives the models of a provider without switching to it.
  ([#26](https://github.com/KATOI-T/SATSUMAESTRO/issues/26))
- A request the provider answers with 429 is not sent again. Before, it was retried up to 9 times
  over about 2 minutes, which does not help when the account has no credits left. Other passing
  errors (408, 409, 5xx and dropped connections) are retried as before.
  ([#56](https://github.com/KATOI-T/SATSUMAESTRO/issues/56))
- The line shown while waiting to send a request again now says why it failed: a server error with
  its status, could not connect, the connection dropped, no response, or a busy server.
  ([#56](https://github.com/KATOI-T/SATSUMAESTRO/issues/56))
- The REPL starts when the provider cannot be used: the local server cannot be reached, there is no
  endpoint, or the key of a cloud is not set. It shows the reason and that `/provider` switches to
  another provider, and sends nothing until it connects. Each message tries to connect again first,
  so a server started later needs no restart. Before, the REPL stopped at startup with exit code 1.
  `satsumaestro prompt` still stops. Code that embeds SATSUMAESTRO gets the reason in
  `Connection.problem` from `connect()` with `allow_unconnected=True`, and `reconnect()` connects a
  runtime again. ([#54](https://github.com/KATOI-T/SATSUMAESTRO/issues/54))
- With Homebrew, the first start after an install or upgrade is no longer slow: the formula compiles
  the bytecode and, on macOS, loads the native libraries once when it installs.
  ([#51](https://github.com/KATOI-T/SATSUMAESTRO/issues/51))
- With Homebrew on Apple silicon Macs with macOS 15 or later, installs and upgrades pour a prebuilt
  bottle instead of building from source, and no longer need Rust and LLVM.
  ([#52](https://github.com/KATOI-T/SATSUMAESTRO/issues/52))

### Removed

- `provider.fallback_model`, which moved the rest of the session to another model on the same
  server when a request failed for good. Settings that still have it are rejected, as with any
  unknown key, so remove it. `FallbackProvider` is gone from `satsumaestro.providers`.
  ([#56](https://github.com/KATOI-T/SATSUMAESTRO/issues/56))

### Fixed

- With no model set (no `--model`, `OLLAMA_MODEL` or `provider.default_model`), nothing is sent.
  `satsumaestro prompt` stops, says where to set the model and lists the models to choose from:
  those on the local server, or the recommended ones on a cloud. The REPL starts, and an
  instruction gets a note to choose a model with `/model` instead of being sent. With `auto`, the
  model chosen there also decides the provider, as it does at startup. Before, the first request
  failed with `model is required`. Resuming a session without a model set uses the
  session's model. Code that embeds SATSUMAESTRO gets `ModelNotSetError` from `connect()`, with the
  list in `models`, unless it passes `model_required=False`.
  ([#26](https://github.com/KATOI-T/SATSUMAESTRO/issues/26))
- A request refused for reasons of the account now says why, with the provider's message, instead
  of only the raw error: no credits left, a rate limit, or a rejected key.
  ([#56](https://github.com/KATOI-T/SATSUMAESTRO/issues/56))
- "The response was cut off" is no longer shown when nothing had come back yet, for example when
  the provider refused the request or could not be reached. Only the error is shown.
  ([#56](https://github.com/KATOI-T/SATSUMAESTRO/issues/56))
- When Ollama cannot be reached, the message says where the URL came from and what to change:
  `provider.base_url` in the settings file that set it (or `/provider ollama <URL>`), `OLLAMA_HOST`
  in the `.env` it was read from or in the environment, `OPENAI_BASE_URL`, or the URL `/provider`
  remembered. Before, it always pointed to `OLLAMA_HOST` in `.env`, which has no effect when the
  settings name the URL. LM Studio and llama.cpp now get the same note, with `LMSTUDIO_HOST` or
  `LLAMACPP_HOST` (in the environment or `.env`) in place of `OLLAMA_HOST`.
  ([#55](https://github.com/KATOI-T/SATSUMAESTRO/issues/55),
  [#54](https://github.com/KATOI-T/SATSUMAESTRO/issues/54))
- Enter answers the questions (the permission card, the plan approval, the screen language and
  trust) even when the terminal was left in raw mode, for example by a REPL that was killed. Before,
  Enter only showed `^M`. The questions are now read in the terminal's line mode, and the mode is
  put back afterwards. A REPL that gets SIGTERM or SIGHUP at its input line now closes it, puts
  the terminal mode back, cleans up as `/exit` does, and exits with 128 plus the signal number.
  Before, it ended at once and left the terminal in raw mode.
  ([#57](https://github.com/KATOI-T/SATSUMAESTRO/issues/57))

## [0.5.2] - 2026-11-17

### Added

- The REPL lists slash commands under the prompt as you type `/`, with their descriptions, and then
  their arguments: the models of the current server for `/model`, and the values of `/provider`,
  `/mode`, `/sub-mode`, `/plan`, `/effort` and `/language`, each with a one-line note (`/provider`
  shows where each provider connects or whether its key is set). The first suggestion is chosen;
  ↑/↓ move the choice, Tab fills it in, Enter runs it and Esc closes the list. Right after a
  command and a space nothing is chosen, so Enter runs the command as typed. Lines that do not
  start with `/`, and paths, get no suggestions.
  ([#25](https://github.com/KATOI-T/SATSUMAESTRO/issues/25))
- `sandbox.env_mode: "allow-list"` passes only basic names (`PATH`, `HOME`, `LANG`, `LC_*`,
  `TMPDIR` and a few more) and the names in `sandbox.env_keep` to bash, hooks and LSP servers, so
  secrets whose names do not look like keys stay out too. The default, `strip`, works as before.
  Code that embeds SATSUMAESTRO can give `ConversationRuntime` and `RuntimeFactory` (bash, also in
  sub-agents), `HookRunner` and `LanguageServers` the environment to start from instead of
  `os.environ`.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))
- `dotenv.into_environ: false` reads `.env` without writing it into the process environment. The
  values are used for SATSUMAESTRO's own settings and keys only, so bash, hooks and LSP servers do
  not get them, and orchestration workers get only the names SATSUMAESTRO reads. The default,
  `true`, works as before.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))
- `redaction.live: true` replaces secrets with `[redacted]` in tool results before they reach the
  model and the screen, in the tool input shown on the screen and in approval cards, and in change
  previews, the same way as in session records. Expansions and shell syntax that runs in a bash
  command stay visible. What runs is unchanged. The default, `false`, works as
  before.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))
- `tools.web_fetch.allowed_hosts` limits where `web_fetch` may go to the listed hosts and their
  subdomains, also through redirects. Other hosts are refused before their names are looked up.
  The default, an empty list, works as before.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))
- `permission.confirm_after_external: true` asks again for the rest of a turn once `web_fetch`,
  `web_search` or an MCP tool has returned content in it (also in a sub-agent): file writes, bash
  commands, MCP tools, sub-agents and further web requests ask even when a rule, the mode or an
  earlier "always" allows them. Provably read-only bash commands and `web_fetch` to a host in
  `tools.web_fetch.allowed_hosts` do not. A sub-agent started after such content is refused them,
  as it cannot ask. The default, `false`, works as before.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))

### Changed

- The `web_search` and `web_fetch` settings now go under `tools` (`tools.web_search` and
  `tools.web_fetch`), next to the other tool settings. Settings at the top level are still read for
  now, with a note at startup naming the file. The environment variables are unchanged.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))
- When `web_fetch` refuses a private or local address, the model is told to leave
  `tools.web_fetch.allow_private_hosts` to the user and to show where to set it, with an example and
  the host that redirected there. Without `allowed_hosts`, it also says that the setting opens every
  private and local address. ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))
- A short message in English, such as `HELLO`, gets a reply in English. Before, a message needed 8
  letters to change the reply language from the one before. Two letters or fewer (`ok`) still keep
  it. The check of the reply still uses `language.min_chars`.
  ([#27](https://github.com/KATOI-T/SATSUMAESTRO/issues/27))
- `satsumaestro`, `satsuma`, `stro` and `python -m satsumaestro` without a command start the REPL,
  and options without a command go to it (`stro -m qwen3:8b`). Commands, `--help` and `--version`
  work as before, and so does `satsumaestro repl`. When stdin or stdout is not a terminal, the help
  is shown as before. ([#22](https://github.com/KATOI-T/SATSUMAESTRO/issues/22))
- `openai` is kept below 3. openai 3 moves to httpx2 and has not been tried against real servers
  yet, and a project that installs SATSUMAESTRO as a dependency could get it.
  ([#35](https://github.com/KATOI-T/SATSUMAESTRO/issues/35))

### Removed

- `/lang`, which was easy to mistake for `/language`. In the REPL the reply language now always
  follows each message. To fix it, start with `--lang ja|en` or set `language.mode` to `fixed`.
  ([#27](https://github.com/KATOI-T/SATSUMAESTRO/issues/27))

### Fixed

- A quoted value given to a secret-like name, such as `DB_PASSWORD='correct horse battery staple'`,
  is now replaced whole in session records. Before, the part after the first space was kept.
  ([#33](https://github.com/KATOI-T/SATSUMAESTRO/issues/33))

## [0.5.1] - 2026-11-09

### OpenAI models ([#2](https://github.com/KATOI-T/SATSUMAESTRO/pull/2))

#### Added

- `provider.openai.hosts` (default `api.openai.com`) names the hosts that get the adjustments for
  OpenAI's own API below, and `provider.openai.negotiate: false` turns off re-sending after a 400.
  Ollama and the other OpenAI-compatible servers get the same requests as before.
- `chat-latest` is recognised as an OpenAI model.

#### Changed

- `/effort` and `provider.sampling.reasoning_effort` accept `none`, `minimal`, `low`, `medium`,
  `high`, `xhigh` and `max`. Each model accepts a different subset.

#### Fixed

- Reasoning models such as `gpt-5-nano` no longer fail on `max_tokens`; the output cap is sent as
  `max_completion_tokens`. After a 400 the request is re-sent in another shape (a lower or no output
  cap, without a rejected sampling value, with effort `none` for tools, then without tools), and the
  shape that worked is remembered per model. A change to the tools is shown once.
- A model that needs the Responses API (the `pro` models) stops at once with a message saying so.

#### Checked models

There is no fixed table of models; requests adapt to each model at run time. Each of these 23 models
replied through `satsumaestro prompt` on `api.openai.com` with a tool available.

- Work as they are: `gpt-5.5`, `gpt-5.4`, `gpt-5.4-mini`, `gpt-5.4-nano`, `gpt-5.2`, `gpt-5.1`,
  `gpt-5`, `gpt-5-mini`, `gpt-5-nano`, `chat-latest`, `o3`, `gpt-4.1`, `gpt-4.1-mini`
- Output cap lowered to 16384 after the first request: `gpt-4o`, `gpt-4o-mini`
- Call tools only with effort `none`, which is sent for them: `gpt-6-luna`, `gpt-6-sol`,
  `gpt-6.1-terra`, `gpt-5.6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`
- Cannot call tools over Chat Completions, so they reply without tools: `gpt-6-astra`, `gpt-6.1-sol`

Deprecated by OpenAI: `gpt-5.4-nano`, `gpt-5.1`, `gpt-5`, `gpt-5-mini`, `gpt-5-nano`, `o3`, the
`gpt-4.1` models and the `gpt-4o` models. Not supported: `gpt-5.5-pro`, `gpt-5.4-pro` and
`gpt-5.2-pro` need the Responses API.

### Anthropic models ([#3](https://github.com/KATOI-T/SATSUMAESTRO/pull/3))

#### Changed

- The effort from `/effort` and `provider.sampling.reasoning_effort` now applies to Claude models
  (`none` and `minimal` are sent as `low`). A level the model does not accept is replaced by the
  nearest one it does, with a one-time notice. If the Models API cannot describe the model, the
  request is sent as before, with effort `high`.

#### Fixed

- Claude Opus 4.5, Sonnet 4.5 and Haiku 4.5 no longer fail with "adaptive thinking is not
  supported". Requests follow each model's capabilities from the Models API: adaptive or budgeted
  thinking, the effort levels it accepts and its output limit.
- When the conversation history has been edited (for example by compaction), thinking blocks that
  no longer match it are dropped instead of failing the request with a 400.

#### Checked models

There is no fixed table of models; requests follow each model's capabilities from the Models API.
Each of these 14 models replied through `satsumaestro prompt` with a tool available. The 4.5 models,
Haiku 5.5, Sonnet 5.5, Opus 5.5 and Fable 5.1 also completed a three-turn session that calls a tool.

- Fable: `claude-fable-5-1`, `claude-fable-5`
- Opus: `claude-opus-5-5`, `claude-opus-5`, `claude-opus-4-8`, `claude-opus-4-7`, `claude-opus-4-6`,
  `claude-opus-4-5-20251101`
- Sonnet: `claude-sonnet-5-5`, `claude-sonnet-5`, `claude-sonnet-4-6`, `claude-sonnet-4-5-20250929`
  (deprecated by Anthropic)
- Haiku: `claude-haiku-5-5`, `claude-haiku-4-5-20251001`

### xAI models ([#4](https://github.com/KATOI-T/SATSUMAESTRO/pull/4))

#### Fixed

- A reasoning effort that a Grok model does not accept no longer fails the request. xAI names the
  rejected parameter only in the error text, which is now read, so the request is re-sent without
  that value and the shape that worked is remembered per model, as for OpenAI.
  `provider.openai.negotiate: false` turns this off for xAI as well.
- `grok-4.20-multi-agent-0309` stops at once with a message saying it needs the Responses API.
- A "model at capacity" error that arrives in the middle of a streamed reply is retried.

#### Checked models

There is no fixed table of models; requests adapt to each model at run time. Each of these 7 models
replied through `satsumaestro prompt` on `api.x.ai`, read a file with a tool, and replied with
reasoning effort `none`, `low` and `max`.

- Accept effort, except `none` and `max`: `grok-4.7`, `grok-4.6`, `grok-4.5`
- Accept effort, except `max`: `grok-4.3`
- Do not accept effort, so it is not sent: `grok-4.20-0309-reasoning`,
  `grok-4.20-0309-non-reasoning`, `grok-build-0.1`

Not supported: `grok-4.20-multi-agent-0309` needs the Responses API. The `grok-imagine` models
generate images and video.

### Dependencies ([#11](https://github.com/KATOI-T/SATSUMAESTRO/pull/11))

#### Security

- `uv.lock` moves to versions that fix the advisories Dependabot reported: mcp 1.30.0, PyJWT
  2.15.1, cryptography 50.0.2 and certifi 2026.10.23, and for development only, virtualenv 21.15.5
  and filelock 4.2.8. The Homebrew formula moves to the same versions.

### LM Studio ([#14](https://github.com/KATOI-T/SATSUMAESTRO/pull/14))

#### Added

- LM Studio is recognised at startup. A server on a local-looking host (`localhost`, a private
  address or `*.local`) is asked once through `/api/v1/models` (`/api/v0/models` on older
  versions). `provider.local.server` (`auto`, `ollama`, `lmstudio` or `generic`) sets the kind
  without asking; a value that conflicts with `provider.ollama.detect` stops when the settings load.
- The window of the loaded model is read and compaction is fitted to it, as for Ollama. Before the
  model is loaded, the model's largest window is assumed and checked again after the first reply.
  When the window is small, the REPL suggests `lms load <model> --context-length <size>`.
- When the REPL closes, it unloads the models it caused LM Studio to load; models you loaded yourself
  stay. `provider.local.unload_on_exit: false` keeps them, and `provider.local.ttl` sets how long a
  model loaded this way stays loaded while idle.
- The loading notice, the missing-model notice (`lms get`) and `satsumaestro doctor --probe` (rows
  `lmstudio`, `lmstudio ctx`, `lmstudio loaded` and `lmstudio role`) cover LM Studio.
- `LM_API_TOKEN` is sent to LM Studio when it requires authentication. Like the API keys, it is
  removed from the environment of child processes and redacted in session records.
  `OPENAI_API_KEY` is not sent to LM Studio when it looks like a cloud key.

#### Changed

- `satsumaestro doctor` shows a `local server` row for an OpenAI-compatible server that is neither
  Ollama nor LM Studio.

#### Fixed

- When LM Studio rejects a request as longer than the model's window, the window is read again, the
  history is compacted and the request is resent once. A second rejection stops the turn as before.

### llama.cpp ([#17](https://github.com/KATOI-T/SATSUMAESTRO/pull/17))

#### Added

- llama.cpp's `llama-server` is recognised at startup through `/props`, asked after LM Studio on a
  local-looking host. `provider.local.server: llamacpp` sets the kind without asking.
- The window of one slot (`n_ctx` in `/props`) is read and compaction is fitted to it. When the
  window is small, the REPL suggests restarting with `-c <size>`, and with more than one slot also
  the size for `--parallel` without `--kv-unified`.
- A server started with one model answers under any name, so the model is not checked and `/model`
  lists that one model. In router mode the model must be one the router lists; one that is not
  loaded yet gets its trained window, checked again after the first reply. When the REPL closes, it
  unloads only the models it caused the router to load (`provider.local.unload_on_exit`).
- The number of slots (`total_slots`) is the server's parallelism for decomposition when
  `decomposition.provider_parallelism` is `auto`.
- `LLAMA_API_KEY` (the key given to `--api-key`) is sent when set. Like the API keys, it is removed
  from the environment of child processes and redacted in session records.
- The loading notice, the missing-model notice and `satsumaestro doctor --probe` (rows `llamacpp`
  and `llamacpp ctx`) cover llama.cpp.
- When the model's chat template does not accept tools (`chat_template_caps` in `/props`), the
  startup and `satsumaestro doctor --probe` (row `llamacpp tools`) say so and suggest
  `--chat-template-file`.

#### Fixed

- When llama-server rejects a request as longer than the window (400 `exceed_context_size_error`),
  the window and the token count it reports are used: the history is compacted, or tool results are
  shortened by the counted amount, and the request is resent once. Before, the turn failed. Such a
  rejection is no longer re-sent first in another shape (for example without strict tools).
- A request that the counted size shows cannot fit, with nothing left to shorten, is not sent
  again. If no reply came in that turn, the request is removed from the conversation, as when it
  does not fit before it is first sent.
- When a local-looking endpoint cannot be reached at startup (for example, llama-server is not
  running yet), SATSUMAESTRO stops at once and says so, instead of retrying for about 100 seconds.
  `satsumaestro doctor --probe` shows it in the `local server` row.
- A reply from llama-server that counts fewer tokens than were sent no longer stops the turn as a
  truncated request. llama-server rejects a request longer than the window instead, and a smaller
  count means the chat template left part of it out (for example the tools).

#### Checked servers

- llama-server b12172 on macOS with gpt-oss-20b: one model (`-c 65536`, and `-c 32768 -np 4` for
  a window of 8192 per slot), `--sleep-idle-seconds`, and router mode (`--models-dir`).

### Switching the provider ([#19](https://github.com/KATOI-T/SATSUMAESTRO/pull/19))

#### Added

- `provider.kind` chooses the provider: `auto` (the default, chosen as before), `ollama`,
  `lmstudio`, `llamacpp`, `openai`, `anthropic` or `xai`. With a kind set, the model ID and
  `OLLAMA_HOST` do not change it, and a local server is not probed.
- `/provider` in the REPL lists the providers with their endpoint or key, and
  `/provider <name|number> [URL] [model]` switches during the session. The switch is saved to
  `~/.satsuma/settings.json`: `provider.kind`, `provider.default_model`, `provider.base_url` for a
  local server, and `provider.profiles.<kind>` so that switching back needs no URL or model. When an
  endpoint, a key or the model is missing, it says what to set and keeps the current provider.
- `LMSTUDIO_HOST` and `LLAMACPP_HOST` give the endpoints of LM Studio and llama.cpp. They are read
  like `OLLAMA_HOST`, with the default ports 1234 and 9931.
- `openai` sends to `https://api.openai.com/v1` with `OPENAI_API_KEY`; `OPENAI_BASE_URL` is not
  needed.
- Switching away from a local server unloads the models used there, as closing the REPL does.

#### Changed

- `/model` saves the model to `~/.satsuma/settings.json` as well.
- The next start uses the provider and model chosen last: `provider.kind`, `provider.base_url` and
  `provider.default_model` in `~/.satsuma/settings.json` win over the project's settings.

#### Fixed

- The `api key` row of `satsumaestro doctor` shows the endpoint actually used
  (`provider.base_url` before `OLLAMA_HOST`), and the `provider` row shows the chosen kind or
  `auto (<kind>)`.
- A history with tool calls made on an OpenAI-compatible server is accepted by Anthropic. Tool ids
  that repeat (such as `call_synth_0`) or that Anthropic does not accept are renumbered when sent.
- Decomposition no longer asks a local server for its parallelism when the model goes to a cloud
  API.

## [0.5.0] - 2026-11-01

First public release.

### Added

- Agentic coding CLI: `satsumaestro repl` (interactive) and `satsumaestro prompt` (one-shot, with
  text or JSON output). The same command is also available as `satsuma` and `stro`.
- Plan mode: the model writes a plan file and asks for approval before changing anything; approved
  plans run step by step. Switch modes with Shift+Tab or `/mode`.
- Permissions: permission modes, a Markdown policy file (`.satsuma/policy.md`), confirmation cards,
  workspace limits for file tools, secret-file protection, and a guard against starting the agent
  from inside itself.
- Directory trust: settings, hooks, MCP servers, LSP servers, `.env` and the policy of a directory are
  loaded only after you trust it.
- Providers: Ollama, OpenAI-compatible servers, OpenAI, Anthropic and xAI. Ollama-specific support for
  context window reporting, keep-alive and unloading models on exit.
- Japanese and English: replies follow the language you write in, and the screen language can be
  chosen with `/language`.
- Web search (SearXNG or DuckDuckGo) and web fetch, both disabled by default.
- Optional features: workspace index (RAG) with local embeddings, language servers (LSP) and MCP
  servers.
- `satsumaestro doctor`, `config`, `session`, `trust`, `models`, `mcp`, `rag` and `eval` commands.
- On native Windows, the CLI stops at startup and points to WSL2.

[0.5.8]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.8
[0.5.7]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.7
[0.5.6]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.6
[0.5.5.2]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.5.2
[0.5.5.1]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.5.1
[0.5.5]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.5
[0.5.4]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.4
[0.5.3]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.3
[0.5.2]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.2
[0.5.1]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.1
[0.5.0]: https://github.com/KATOI-T/SATSUMAESTRO/releases/tag/v0.5.0
