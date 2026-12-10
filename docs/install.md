# Requirements and installation

English | [日本語](install.ja.md)

## Requirements

- macOS, Linux, or Windows 10 or 11 (x64) with [Git for Windows](https://gitforwindows.org/) (see
  [Windows](#windows)). On Windows, you can also use it inside WSL2.
- Python 3.12 or later (`uv` installs it for you if needed).
- A model that supports **tool calling**, served by Ollama or another provider (see
  [Providers](providers.md#providers)). Some models only print tool calls as text and cannot run tools; with
  such a model SATSUMAESTRO stops with a clear error instead of showing raw JSON as the answer.

## Install

Install it in one of these ways. `satsumaestro`, `satsuma` and `stro` are the same command, and
`satsumaestro --version` shows what you installed.

**uv**

```bash
uv tool install satsumaestro
```

Remove it with `uv tool uninstall satsumaestro`.
If you do not have [uv](https://docs.astral.sh/uv/) yet: `curl -LsSf https://astral.sh/uv/install.sh | sh`
(on Windows, see [Windows](#windows)).

**Homebrew** (macOS and Linux)

```bash
brew install katoi-t/tap/satsumaestro
```

Remove it with `brew uninstall satsumaestro`. On Apple silicon Macs with macOS 15 or later,
Homebrew installs a prebuilt bottle. Elsewhere, installs and upgrades build from source and take
about 10 minutes.

**pipx**

```bash
pipx install satsumaestro
```

Remove it with `pipx uninstall satsumaestro`.

**pip** (inside a virtual environment)

```bash
pip install satsumaestro
```

Remove it with `pip uninstall satsumaestro`. `satsumaestro update` shows the command for a pip
install but does not run it.

**The latest source from GitHub**

```bash
uv tool install git+https://github.com/KATOI-T/SATSUMAESTRO
```

Remove it with `uv tool uninstall satsumaestro`.

### Updating

`satsumaestro update` (or `stro update`) finds how SATSUMAESTRO was installed, shows the installed
and the latest version with the command for that install, and runs it once you confirm (`-y` skips
the question):

| Installed with | Command |
|---|---|
| uv | `uv tool upgrade satsumaestro` |
| pipx | `pipx upgrade satsumaestro` |
| Homebrew | `brew upgrade satsumaestro` |
| pip | `pip install -U satsumaestro` (shown, not run) |

When a newer version is out, the REPL says so under the key guide when it starts. In the REPL, `/update`
shows the versions; leave the REPL to run the update.

On Windows, `satsumaestro update` shows the command and does not run it, because a running
SATSUMAESTRO keeps its own files in use. Quit every SATSUMAESTRO, including the REPL in other
windows, then run the command.

### Windows

SATSUMAESTRO runs on Windows 10 and 11 (x64). Windows on Arm is not supported, because the
`sqlite-vec` package it uses has no build for it. You can also use SATSUMAESTRO inside WSL2, where it
runs as on Linux ([Inside WSL2](#inside-wsl2)).

The bash tool and hooks run commands in Git Bash from [Git for Windows](https://gitforwindows.org/),
so install it first. Without it, SATSUMAESTRO starts but cannot run commands or hooks; when a
PreToolUse hook is set, every tool call is then denied. The `shell` row of `satsumaestro doctor`
says what was found. For now, commands do not run in PowerShell, cmd or WSL.

In PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
```

Open a new terminal so that `uv` is found, then:

```powershell
uv tool install satsumaestro
satsumaestro doctor
```

The `shell` row should be `ok` with `Git Bash (…\bin\bash.exe)`. If `satsumaestro` is not found,
run `uv tool update-shell` and open a new terminal. Then continue with the
[quick start](models.md#quick-start-with-ollama), with Ollama for Windows or another provider. `~` there is
your user folder, so the settings file is `%USERPROFILE%\.satsuma\settings.json`.

If Windows says that `satsumaestro.exe` or `stro.exe` "was blocked by an application control
policy", see [Smart App Control](#smart-app-control).

What is different on Windows:

- If Git for Windows is not in its default place, set `SATSUMA_GIT_BASH_PATH` (in the environment or
  `.env`) to the full path of `bin\bash.exe` in that install.
- The model is told that commands run in Git Bash, where `C:\Users\me` is `/c/Users/me`, and that
  paths take `/`. The file tools accept both forms.
- In hook commands, write Windows paths with `/` (`C:/Users/me/check.py`) or quote them: bash drops
  the `\` of an unquoted path.
- A bash command and every process it starts run in one Job Object, so a timeout, Ctrl+C or
  stopping a background command stops all of them.
- A command that runs another shell (`cmd`, `powershell`, `wsl`, `start` and others) or changes
  Windows system state (`reg`, `taskkill`, `icacls`, `robocopy`, `attrib` and others) always asks,
  also in `danger-full-access`. It does not run in `read-only` mode and cannot be remembered with
  `a`. These commands are known by name from a fixed list; a Windows command that is not on the
  list is treated like any other command.
- A deletion of the Git install folder or of an existing path under `C:\Windows`,
  `C:\Program Files` or `C:\ProgramData` is refused, whether it comes from a file tool or from
  `rm`, `rmdir`, `unlink` or `find -delete` in bash. This check does not look inside another shell
  that you allow, such as `cmd`: a command run there can still delete these paths.
- The file tools refuse names that Windows reads as something else: alternate data streams
  (`a.txt:s`), reserved names (`NUL`, `CON` and others) and names that end with a dot or a space.
- A terminal does not always start in your user folder: PowerShell run as administrator, for
  example, starts in `C:\Windows\System32`. SATSUMAESTRO works on the folder it is started in, so
  `cd` to the folder you want to work in first. In a folder it cannot write to, it says that the
  session cannot be saved and keeps working, but that conversation cannot be resumed after you
  quit.

#### Smart App Control

Smart App Control in Windows 11 blocks programs that are not signed. `satsumaestro.exe`,
`satsuma.exe` and `stro.exe` are small launchers that `uv tool install` writes on your machine, and
they are not signed, so with Smart App Control on, the commands fail:

```
Program 'stro.exe' failed to run: ... This file was blocked by an application control policy.
```

Smart App Control can be off, on, or in evaluation mode. In evaluation mode, Windows can turn it on
later by itself, so commands that worked before can stop. You can see the state in Windows Security
(App & browser control > Smart App Control settings) or in the `smart app control` row of
`satsumaestro doctor`. `Get-AuthenticodeSignature "$env:USERPROFILE\.local\bin\stro.exe"` shows
`NotSigned` for the launcher.

To use SATSUMAESTRO with Smart App Control on:

1. Install it with the Python from python.org. A Python that uv installs for you is not signed
   either, and Smart App Control blocks it too.
   ```powershell
   winget install --id Python.Python.3.13 -e
   ```
   Open a new terminal, then:
   ```powershell
   uv tool install --reinstall --no-managed-python --python 3.13 satsumaestro
   ```
2. Put `.cmd` launchers in front of the `.exe` ones. This runs SATSUMAESTRO through its Python, so
   it works while the `.exe` launchers are blocked:
   ```powershell
   & "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro install-launcher
   ```
   It writes `satsumaestro.cmd`, `satsuma.cmd` and `stro.cmd` to `%LOCALAPPDATA%\satsumaestro\bin`
   and puts that folder first on your user `PATH`. Open a new terminal, and `satsumaestro`,
   `satsuma` and `stro` start again, in PowerShell and in cmd. They keep working after
   `uv tool upgrade satsumaestro`.
3. Run `satsumaestro doctor`. Besides `smart app control`, the `launcher` row shows which file each
   command starts and whether it is signed, and the `python` row shows whether the Python is signed.
   When something would be blocked, the row says what to do.

If a folder on the system `PATH` has a file with one of these names, that file still starts first.
`install-launcher` tells you so; remove the folder from the system `PATH`, or start SATSUMAESTRO
with the `.cmd` name (for example `stro.cmd`).

The `.cmd` launchers go through cmd, which brings two limits:

- cmd reads the arguments before SATSUMAESTRO does. Spaces, Japanese text and a single `%` pass
  unchanged, but `&` and `|` split the command, `^` is dropped, and a variable name between two `%`
  (such as `%OS%`) is replaced by its value. PowerShell adds quotes only around an argument with a
  space, so `stro --cwd C:\R&D` runs `D` as a separate command. For such arguments, use
  `& "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro` in place of `stro`.
- Once you have pressed Ctrl+C in a session, cmd asks `Terminate batch job (Y/N)?` after
  SATSUMAESTRO exits. SATSUMAESTRO has already exited; answer `N` to go back to the prompt.

To remove the launchers and the `PATH` entry, run the long form below. Run through `stro`, it
removes them too, but cmd then cannot find the running `stro.cmd`, prints an error and exits with 1.

```powershell
& "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro install-launcher --remove
```

#### Inside WSL2

1. Open PowerShell as administrator ("Run as administrator"), install WSL2 with Ubuntu, and restart
   Windows:
   ```powershell
   wsl --install
   ```
2. After the restart, Ubuntu opens and asks you to create a Linux user name and password. Later,
   start it from the Start menu or with `wsl` in PowerShell. `wsl -l -v` should show `VERSION 2`.
3. In the Ubuntu terminal, install uv and SATSUMAESTRO:
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   source $HOME/.local/bin/env        # or open a new terminal
   uv tool install satsumaestro
   ```
4. Set up Ollama in one of two ways, then continue with the [quick start](models.md#quick-start-with-ollama):
   - **Inside Ubuntu** (simplest): `curl -fsSL https://ollama.com/install.sh | sh`. With an NVIDIA GPU,
     install the latest NVIDIA driver on Windows; WSL2 uses it, so do not install a GPU driver
     inside Ubuntu.
   - **Ollama for Windows**: to connect to it from WSL2, see Microsoft's
     [Accessing network applications with WSL](https://learn.microsoft.com/windows/wsl/networking).
5. Keep your projects in the Linux file system (for example `~/projects`), not under `/mnt/c/`.
   Reading and writing Windows files from WSL2 is much slower.
