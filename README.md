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

SATSUMAESTRO writes code securely by repeating one loop to read code, design changes, edit files and
run commands: stream the model's reply, call tools, check permissions, run them and return the
results. It is built mainly for local LLMs, and it also works with
[supported cloud LLMs](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/providers.md#providers).

Recommended models are listed under
[Choosing a model](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/models.md#choosing-a-model).

<p align="center">
  <img alt="SATSUMAESTRO in a terminal with gpt-oss:120b: asked to run python test_stats.py and fix what fails, it runs the test after asking permission, reads stats.py, edits median to sort its input, and reruns the test, which passes." src="https://raw.githubusercontent.com/KATOI-T/SATSUMAESTRO/main/docs/images/repl.svg" />
</p>

## Comparison with other tools

We ran all 225 Aider Polyglot tasks with each harness, using the same model (gpt-oss:120b) under
the same conditions.

Compared with OpenCode, the pass rate and speed were about the same, while token use was about
half.

![Aider Polyglot, 225 tasks with gpt-oss:120b. Tasks passed: SATSUMAESTRO 212, OpenCode 219, aider 105. Tokens per passed task: 104K, 221K and 28K. Median time per task: 73 s, 75 s and 62 s.](https://raw.githubusercontent.com/KATOI-T/SATSUMAESTRO/main/docs/images/polyglot-comparison.png)

| | SATSUMAESTRO | OpenCode 2.1.2 | aider 0.86.2 |
|---|--:|--:|--:|
| Passed (up to 2 tries) | 212 (94.2%) | 219 (97.3%) | 105 (46.7%) |
| Passed on the first try | 183 (81.3%) | 186 (82.7%) | 36 (16.0%) |
| Failed | 13 | 6 | 120 |
| Time per task, median | 73 s | 75 s | 62 s |
| Tokens per passed task | 104K | 221K | 28K |
| Round trips per task, median | 8 | 13 | 2 |

To run the benchmark yourself, see
[CONTRIBUTING.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CONTRIBUTING.md#evaluations).

## Installation

```bash
uv tool install satsumaestro
```

or

```bash
brew install katoi-t/tap/satsumaestro
```

See [Requirements and installation](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/install.md)
for details.

## Quick start

Set the server and the model in `~/.satsuma/settings.json`.

For Ollama on your own machine:

```json
{
  "provider": {
    "base_url": "http://localhost:11434/v1",
    "default_model": "gpt-oss:20b"
  }
}
```

Then start it in your project:

```bash
stro
```

`satsumaestro` and `satsuma` start it too.

The model needs a context window of 16K tokens or more; see
[Models and the context window](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/models.md).
For LM Studio and other servers, and for cloud LLMs, see
[Servers and providers](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/providers.md).

Once it is running, Shift+Tab switches between two modes:

- **code** (default): reads and edits the files in your project. It asks before running Bash
  commands that are not read-only and before deleting files.
- **plan**: only reads files and writes a plan, then asks you to approve the plan before building
  it.

## Guides

- [Requirements and installation](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/install.md): supported systems, installing with uv,
  Homebrew, pipx, pip or from the GitHub source, updating, and Windows
- [Models and the context window](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/models.md): a quick start with Ollama, choosing a
  model, and setting the context window
- [Using the REPL](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/repl.md): commands, the input box, modes, languages and what the
  screen shows
- [Servers and providers](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/providers.md): Ollama, LM Studio, llama.cpp and the cloud
  providers, and a server on another machine
- [Settings](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/settings.md): settings files and trust, instruction files, web search and
  web fetch, and optional features (RAG, LSP, MCP, skills)
- [Permissions and safety](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/permissions.md): the permission policy, confirmation cards,
  the jail, secret files and the limits of the sandbox

## About the project

- **License**: SATSUMAESTRO is licensed under the [Apache License 2.0](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/LICENSE). Notices for
  third-party material in the tests and evaluation suites are in [NOTICE](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/NOTICE).
- **Trademark**: SATSUMAESTRO is a trademark of KATO IT, LLC (application pending). See
  [TRADEMARK.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/TRADEMARK.md) for how the name may be used.
- **Official sources**: the only official repository and distribution channels are
  <https://github.com/KATOI-T/SATSUMAESTRO>, the `satsumaestro` package on PyPI
  (<https://pypi.org/project/satsumaestro/>) and the Homebrew tap `katoi-t/tap`
  (<https://github.com/KATOI-T/homebrew-tap>). Copies elsewhere are not maintained by us.
- **Changes**: see [CHANGELOG.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CHANGELOG.md).
- **Security**: report vulnerabilities privately, as described in [SECURITY.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/SECURITY.md).
- **Contributing**: see [CONTRIBUTING.md](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CONTRIBUTING.md) (development setup, tests and the
  DCO sign-off) and our [Code of Conduct](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/CODE_OF_CONDUCT.md).
