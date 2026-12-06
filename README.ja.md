<p align="center">
  <img alt="" src="docs/images/icon.svg" width="180" /><br />
  <img alt="SATSUMAESTRO" src="docs/images/wordmark.svg" width="480" />
</p>
<p align="center">ローカルLLMで動作するエージェント型コーディングCLIです。</p>
<p align="center">
  <a href="https://pypi.org/project/satsumaestro/"><img alt="PyPI" src="https://img.shields.io/pypi/v/satsumaestro?style=flat-square" /></a>
  <a href="https://pypi.org/project/satsumaestro/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/satsumaestro?style=flat-square" /></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/pypi/l/satsumaestro?style=flat-square" /></a>
  <a href="https://github.com/KATOI-T/homebrew-tap"><img alt="Homebrew" src="https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2FKATOI-T%2Fhomebrew-tap%2Fmain%2FFormula%2Fsatsumaestro.rb&search=satsumaestro-(%5Cd%2B%5C.%5Cd%2B%5C.%5Cd%2B)&replace=%241&label=homebrew&style=flat-square" /></a>
</p>
<p align="center">
  <a href="README.md">English</a> |
  <a href="README.ja.md">日本語</a>
</p>

---

SATSUMAESTROは、コードを読み、計画を立て、ファイルを書き換え、コマンドを実行する、という作業を「モデルの応答を流す → ツールを呼ぶ → 権限を確かめる → 実行する → 結果を返す」の繰り返しで、作業が終わるまで進めます。ローカルLLMでうまく動くように作っていて、クラウドLLMも使えます。

## 目次

- [動作環境と入れ方](docs/install.ja.md)
- [モデルと文脈の窓](docs/models.ja.md)
- [ほかのツールとの比較](#ほかのツールとの比較aider-polyglot)
- [REPLの使い方](docs/repl.ja.md)
- [サーバとプロバイダ](docs/providers.ja.md)
- [設定](docs/settings.ja.md)
- [権限と安全](#権限と安全)
- [貢献・セキュリティ・ライセンス](#貢献セキュリティライセンス)

## ほかのツールとの比較（Aider Polyglot）

同じモデル・同じ題・同じ条件で、ハーネスだけを替えて、Aider Polyglotの全225題（C++・Go・Java・JavaScript・Python・Rust）を解かせました（当社調べ・2026-10-30）。

![Aider Polyglotの225題（gpt-oss:120b）。合格した題はSATSUMAESTRO 212・OpenCode 219・aider 105。合格1題あたりのトークンは10.4万・22.1万・2.8万。1題の時間の中央値は73秒・75秒・62秒。](docs/images/polyglot-comparison.ja.png)

| | SATSUMAESTRO | OpenCode 2.1.2 | aider 0.86.2 |
|---|--:|--:|--:|
| 合格（2回まで） | 212（94.2%） | 219（97.3%） | 105（46.7%） |
| 1回目で合格 | 183（81.3%） | 186（82.7%） | 36（16.0%） |
| 不合格 | 13 | 6 | 120 |
| 1題の時間（中央値） | 73秒 | 75秒 | 62秒 |
| 合格1題あたりのトークン | 約10.4万 | 約22.1万 | 約2.8万 |
| 1題の往復（中央値） | 8 | 13 | 2 |

自分で回す手順は[CONTRIBUTING.md](CONTRIBUTING.md#evaluations)（英語）にあります。

## 権限と安全

既定の権限モードは`workspace-write`で、読み取り系のツールと作業場所の中への書き込みは確認なしで動き、bashのコマンドと削除は確認が必要です。`repl`（対話）は確認カード（`許可しますか？ [y=許可 / n=拒否 / a=永続許可 / d=詳細]:`）を出し、`prompt`（非対話）は確認が必要なツールを自動で拒否します（入力待ちで止まらないため）。

権限は`.satsuma/policy.md`の1ファイル（Deny・Ask・Allowの規則と基準のモード）で設計できます。[`.satsuma/policy.md.example`](https://github.com/KATOI-T/SATSUMAESTRO/blob/main/.satsuma/policy.md.example)から始めてください。ファイルが無ければ既定のモードで動きます。`path`の規則は、作業ディレクトリから解決した形のパスと照らします。`./src/a.py`・`lib/../src/a.py`・絶対パスのどれで書かれても`src/a.py`の規則に当たり、リンクは先を辿り、作業ディレクトリの外のパスは絶対パスのままです。DenyとAskの規則は、書かれたままの形でも、大文字と小文字を区別しない読み方でも照らします。

**既定で確認なしに動くもの**

- 読み取り系のツール: `read_file`・`glob_search`・`list_directory`・`grep_search`・`rag_search`
- 作業場所の中への書き込み: `write_file`・`edit_file`・`append_file`・`notebook_edit`（秘密ファイルとSATSUMAESTRO自身の設定ファイルは確認になります。下を参照）
- 証明可能に読み取りだけのbash（`ls`・`cat`・`head`・`grep <file>`・`find`・`git status`・`git log`・`git diff`など）。次のものは確認（非対話では拒否）になります: 書き込み・リダイレクト（`>`）・`$`を含む変数展開・環境変数の前置（`FOO=1 cmd`）・作業場所の外のパス（`/etc/hosts`、`~/`）・秘密ファイル・再帰検索（`grep -r` / `rg`）。`.satsuma/policy.md`のDeny / Askの規則が常に優先されます。無効にするなら`"permission": {"bash_auto_allow": "off"}`
- 確認なしで走らせたgitには`safe.bareRepository=explicit`と`core.fsmonitor=false`を重ね、作業ディレクトリに置かれたbareリポジトリを暗黙には開きません

**秘密ファイル**（`.env`・`.env.*`・`*.pem`・`*.key`・`.ssh/`など）: ファイルのツール（`read_file`・`edit_file`・`write_file`・`append_file`・`notebook_edit`）は、ほかで読み書きを許していても、秘密ファイルを指すときは確認になります（非対話では拒否）。`grep_search`は秘密ファイルを読まずに飛ばし、飛ばしたファイルを1行で書きます。`rag ingest`も索引に入れません。確認なしで読ませたいファイルは、`.satsuma/policy.md`の`## Allow`に`- read_file when path glob: .env`のようにパスを名指しして書くか、確認カードで`a`を選びます。`"permission": {"secret_access": "deny"}`で確認でなく拒否になります。

**SATSUMAESTRO自身の設定**: `.satsuma.json`と`.env`への書き込みは、どの権限モードでも、`## Allow`にパスを名指ししていても、必ず確認になります。`a`では覚えられません（非対話では拒否）。これらのファイルに書くbashも同じです。

**webやMCPの内容の後**: `"permission": {"confirm_after_external": true}`にすると、ターンの中で`web_fetch`・`web_search`・MCPのツールが内容を返した後は、そのターンの残りで、ファイルの書き込み・bash・MCPのツール・サブエージェント・さらなるwebへの問い合わせが確認になります。ルール・モード・前の`a`で許可していても確認です（非対話では拒否）。読むだけと確かめられるbashと、`tools.web_fetch.allowed_hosts`にあるホストへの`web_fetch`は、確認なしのままです。サブエージェントがそのターンに読んだ内容も数えます。サブエージェントは確認を出せないので、外の内容の後に動き出したサブエージェントでは、これらは拒否になります。次の発言で元に戻ります。既定はオフです。

**サンドボックスの限界**: bashは作業場所を作業ディレクトリにして動き、リダイレクトの先は作業場所の中に限られます。OSのレベルの隔離（namespace・seccomp）はしません。bashの検証は補助の警告の層で、最後の守りは作業場所の制限（jail）と権限ポリシーです。

**鍵と記録**: SATSUMAESTROが読むプロバイダの鍵（`ANTHROPIC_API_KEY`・`OPENAI_API_KEY`・`XAI_API_KEY`・`SATSUMA_EMBED_API_KEY`・`LM_API_TOKEN`・`LLAMA_API_KEY`）と`*_API_KEY`に合う名前は、子プロセス（bash・フック・LSPサーバ）の環境から外します（`sandbox.env_strip` / `sandbox.env_keep`で調整）。`sandbox.env_mode`を`allow-list`にすると、子プロセスには基本の名前（`PATH`・`HOME`・`USER`・`LOGNAME`・`SHELL`・`TERM`・`COLORTERM`・`LANG`・`LANGUAGE`・`LC_*`・`TZ`・`TMPDIR`・`TMP`・`TEMP`・`XDG_*`とWindowsのシステムの名前）と`sandbox.env_keep`の名前（`SSH_AUTH_SOCK`・プロキシなど）だけを渡します。`config show`は`mcp_servers.*.env`の値を伏せます。セッションの記録（`.satsuma/sessions/`）は、上の鍵の値・秘密らしい名前に渡した値（`API_KEY=…`・`password: …`など）・`Authorization:`のヘッダ・URLのクエリの鍵・鍵の形のトークン（`sk-…`・`ghp_…`など）を`[redacted]`に伏せて保存します。ツールの出力にあるそれ以外の秘密は、そのまま残ります。`redaction.live`を`true`にすると、同じ値を、モデルと画面に渡す前のツールの結果、画面（ツールの行・`/expand`）と確認のカードに出すツールの入力、変更のプレビューでも伏せます（書きかけのツールの引数は流して見せなくなります）。ただしbashのコマンドの中では、秘密らしい名前の後ろにある`$VAR`・`$(…)`などの展開と実行される記号は伏せず、その前後の文字だけを伏せます。実行する内容は変わりませんが、モデルは読んだ鍵を書き写せなくなります。モデルは鍵を`[redacted]`として読むので、鍵のあるファイルを丸ごと書き直すと、ファイルに`[redacted]`が入ることがあります。

**テレメトリー**: SATSUMAESTROは利用状況をどこにも送りません。`telemetry.enabled`（既定で無効）は、`/insights`のためにターンとツールの実行をメモリの中で数えるだけです（`telemetry.jsonl_file`を設定すれば手元のファイルにも書きます）。REPLは1日に1回、PyPI（Homebrewで入れたときはGitHubのtap）に最新の版を聞きます。送るのはUser-AgentのSATSUMAESTROの版だけです。止めるには、設定に`update_check: false`を書くか、`SATSUMA_NO_UPDATE_CHECK=1`を設定します。

脆弱性を見つけたら、[SECURITY.md](SECURITY.md)（英語）の手順で非公開に報告してください。

## 貢献・セキュリティ・ライセンス

- **貢献**: [CONTRIBUTING.md](CONTRIBUTING.md)（開発の準備・テスト・DCOの署名。英語）と[行動規範](CODE_OF_CONDUCT.md)をご覧ください
- **セキュリティ**: 脆弱性は[SECURITY.md](SECURITY.md)の手順で非公開に報告してください
- **変更履歴**: [CHANGELOG.md](CHANGELOG.md)
- **ライセンス**: SATSUMAESTROは[Apache License 2.0](LICENSE)で公開しています。テストと評価に含めた第三者の素材の表示は[NOTICE](NOTICE)にまとめています
- **商標**: SATSUMAESTROはKATO IT, LLCの商標です（出願中）。名前の使い方は[TRADEMARK.md](TRADEMARK.md)をご覧ください
- **公式の配布元**: 公式のリポジトリと配布元は<https://github.com/KATOI-T/SATSUMAESTRO>・PyPIの`satsumaestro`（<https://pypi.org/project/satsumaestro/>）・Homebrewのtap `katoi-t/tap`（<https://github.com/KATOI-T/homebrew-tap>）だけです。ほかの場所の写しは私たちが管理するものではありません

SATSUMAESTROはAnthropicともOpenAIとも無関係です。ほかのツール向けの指示ファイル（Claude Codeの`CLAUDE.md`、OpenAI Codexなどの`AGENTS.md`）をそのまま読め、`<system-reminder>`タグなどClaude Codeの慣習の一部とも互換です。記載の製品名は、それぞれの持ち主の商標です。
