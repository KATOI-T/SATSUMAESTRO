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
- [Permissions and safety](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/docs/permissions.md)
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
