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
- [プロバイダ](#プロバイダ)
- [設定と信頼](#設定と信頼)
- [権限と安全](#権限と安全)
- [Web検索とWeb取得](#web検索とweb取得)
- [任意の機能](#任意の機能)
- [別のマシンのOllamaを使う](#別のマシンのollamaを使う)
- [LM Studioで使う](#lm-studioで使う)
- [llama.cppで使う](#llamacppで使う)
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

SATSUMAESTROは0.5.0の直前の開発版で測りました。自分で回す手順は[CONTRIBUTING.md](CONTRIBUTING.md#evaluations)（英語）にあります。

## プロバイダ

プロバイダは、REPLの`/provider`か設定の`provider.kind`で選びます（`ollama`・`lmstudio`・`llamacpp`・`openai`・`anthropic`・`xai`）。`/provider`だけで、プロバイダごとの接続先か鍵の有無を出します。`/provider <名前> [URL] [モデル]`で会話の途中に切り替え、`~/.satsuma/settings.json`に保存します。`/model`もモデルをそこに保存し、次の起動では最後に選んだプロバイダとモデルを使います。モデルを付けない`/provider <名前>`は、そこで前に使ったモデルを使い、無ければモデルなしで切り替えます。どちらでも、そこで選べるモデルを出します（`/model`で選びます）。`openai`・`anthropic`・`xai`では、`/model`だけでSATSUMAESTROで確かめたモデルを出します（`satsumaestro models`でも見られます）。ほかのモデルのIDも使えます。

```text
/provider llamacpp http://192.168.1.20:9931/v1
/provider ollama
/provider anthropic claude-sonnet-5-5
/provider xai grok-4.3
```

- ローカルのサーバの接続先は、`provider.base_url`か、`OLLAMA_HOST`・`LMSTUDIO_HOST`・`LLAMACPP_HOST`（ホスト・`ホスト:ポート`・URL。環境変数か`.env`）。設定の`provider.base_url`がこれらより優先し、`/provider`は切り替えた先のURLをそこに書きます
- クラウドには、環境変数か`.env`のAPIの鍵が要ります。鍵は設定に書きません
- REPLは起動時に、トークンを使わない要求でそれぞれの鍵を確かめ、断られた鍵を`/provider`の一覧に赤で「無効な鍵」と出します。`satsumaestro doctor --probe`は今のプロバイダの鍵を確かめます
- 起動時にプロバイダを使えない（サーバに届かない・接続先が無い・鍵が無い）ときも、REPLは理由を出して開き、つながるまで指示を送りません。`/provider`で切り替えるか、サーバを起こしてから送り直します。`satsumaestro prompt`は止まります
- `provider.kind`を決めると、モデルIDや`OLLAMA_HOST`ではプロバイダが変わりません。下の自動の選び方に戻すには`"kind": "auto"`にします

`auto`（既定）では、リクエストを送るプロバイダは次の順に決まります。

1. `provider.base_url`か`OLLAMA_HOST`がある → その接続先（OpenAI互換）。このとき、モデル名だけでは有料のクラウドのAPIへ送りません
2. モデルIDでプロバイダが分かる（`claude-…`・`gpt-…`・`grok-…`など）→ そのプロバイダ
3. `OPENAI_BASE_URL`がある → そのOpenAI互換のサーバ（LM Studio・llama.cpp・mlx-lm・vLLM・OpenRouterなど）
4. 最初に見つかったAPIの鍵: `OPENAI_API_KEY`・`ANTHROPIC_API_KEY`・`XAI_API_KEY`
5. どれも無ければOpenAI互換。接続先の設定の仕方（`provider.base_url`・`OPENAI_BASE_URL`・`OLLAMA_HOST`）を案内します

接続先を設定しないと、環境のAPIの鍵でクラウドのプロバイダを選ぶことがあります。手元やLANの中だけで使うなら、`provider.base_url`か`OLLAMA_HOST`を設定してください。

モデルは`--model` / `-m`・`OLLAMA_MODEL`・設定の`provider.default_model`のどれかで指定します。どれも無ければ、`satsumaestro prompt`は何も送らずに止まり、指定する場所と選べるモデルを出します。REPLは起動し、指示を送る前に`/model`で選ぶよう案内します。

## 設定と信頼

設定は次の順に重ね（後勝ち）、明示値の無い項目だけを`.env`と環境変数で補います。

1. `~/.satsuma/settings.json`（ユーザー設定。置き場所は`SATSUMA_CONFIG_HOME`で変えられる）
2. `.satsuma.json`
3. `.satsuma/settings.json`
4. `.satsuma/settings.local.json`

ただし、最後に選んだプロバイダとモデル（ユーザー設定の`provider.kind`・`provider.base_url`・`provider.default_model`）は、2〜4より優先します。

2〜4・`.env`・`.satsuma/memory.md`・スキルの置き場所は、作業ディレクトリからgitの根まで（gitの外なら作業ディレクトリだけ）を探し、いちばん近いものを使います。`.satsuma/policy.md`は重ねます。gitの根から作業ディレクトリまでのすべての`policy.md`の規則が効くので、根のDenyはサブディレクトリでも効きます。基準のモードは、`mode:`を書いたいちばん近いファイルのものです。

`.env`の値はプロセスの環境に書かれるので、bash・フック・LSPサーバにも見えます。`dotenv.into_environ`を`false`にすると、SATSUMAESTROの設定と鍵にだけ使います。このとき、プロキシの設定などライブラリが自分で読む値は、シェルで設定したときだけ効きます。

会話の記録・計画・索引などの手元の状態は`.satsuma/`の下に書きます。初めて書くときに`.satsuma/.gitignore`を置き、これらがコミットされないようにします（`settings.json`・`policy.md`・`memory.md`・`skills/`は共有できるまま）。

2〜4・`.env`・`.satsuma/policy.md`・`.satsuma/memory.md`・`.satsuma/skills`はリポジトリに同梱でき、フック・MCPサーバ・LSPサーバ・権限モード・接続先を書けるので、**信頼したディレクトリでだけ**読みます。

- 初めて開くディレクトリでは、`repl`が起動時に確認します（`y`信頼して記録する・`n`今回は読まずに続ける・`q`終了）。記録は`~/.satsuma/trusted.json`で、根（gitの根、無ければそのディレクトリ）の配下をまとめて信頼します
- 非対話（`prompt`・`eval`・`config`・`mcp`・`rag`）は確認を出しません。信頼していなければ読まずに続け、stderrに1行案内します
- `satsumaestro trust`（記録）・`trust list`（一覧）・`trust remove`（外す）。今回だけ信頼するなら、`repl`・`prompt`・`session`・`eval`・`config`・`mcp`・`rag`・`doctor`に`--trust`（記録しない）を付けます。状態は`doctor`の`trust`行で見られます
- 信頼していないディレクトリでは、確認カードの`a`（永続許可）はそのセッションの中だけになります
- プロバイダの接続先など、どのディレクトリでも使う設定は1のユーザー設定に置いてください

### 指示ファイル

作業場所の根（gitの根。gitの外では`.satsuma/`か`.satsuma.json`のある祖先、無ければ作業ディレクトリ）と作業ディレクトリの2か所で、指示ファイルを1つずつ読んでsystem promptに載せます（同じ場所なら1つ）。途中のディレクトリと、根より上は見ません。

それぞれの場所で次の順に探し、最初に見つかった1つだけを読みます。`SATSUMA.md`を置けば、同じ場所の`CLAUDE.md`・`AGENTS.md`は読みません（空のファイルは無いものとして次を探します）。

1. `.satsuma/SATSUMA.md` → `SATSUMA.md`
2. `.satsuma/CLAUDE.md` → `CLAUDE.md`
3. `.satsuma/AGENTS.md` → `AGENTS.md`

- 根が先、作業ディレクトリが後に並ぶので、食い違ったときは作業ディレクトリの方が後から効きます
- 読む量は2つの合計で16,000字までです。超えた分は切り、切ったファイルと載せきれなかったファイルのパスをモデルに伝えます（必要ならモデルが`read_file`で読みます）
- 指示ファイルは実行されない文なので、信頼していないディレクトリでも読みます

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

## Web検索とWeb取得

どちらも**既定で無効**で、モデルにツールとして見せません。設定は`tools`の下に書きます（`tools.web_search`と`tools.web_fetch`）。0.5のように最上位に書いた設定（`web_search`と`web_fetch`）も当面は読み、起動時にそのファイルを示して知らせます。

**Web検索**（`web_search`）は、モデルが組み立てた検索語を第三者のサービスへ送るので、使う人が検索先を選びます。おすすめは[SearXNG](https://github.com/searxng/searxng)の自前ホストです。

```json
{"tools": {"web_search": {"provider": "searxng", "base_url": "http://localhost:8080"}}}
```

SearXNGのDockerの設定はリポジトリの[`docker/`](https://github.com/KATOI-T/SATSUMAESTRO/tree/main/docker)にあります（cloneの中で`make searxng-up`）。`"provider": "duckduckgo"`も選べますが、DuckDuckGoの非公式のHTML版を使う形で、利用規約とbot判定の対象になり、連続して使うと検索が沈黙することがあります。環境変数`SATSUMA_WEB_SEARCH_PROVIDER` / `SATSUMA_WEB_SEARCH_BASE_URL`でも設定できます。

**Web取得**（`web_fetch`）は、URLのページを読みます。`{"tools": {"web_fetch": {"enabled": true}}}`（または`SATSUMA_WEB_FETCH_ENABLED=true`）で有効にします。有効にしたとき:

- セッションで最初の取得の前に、宛先のホストを示して確認します（非対話では拒否）
- 公開されていない宛先（`localhost`・`10.x` / `192.168.x`などの私有アドレス・クラウドのメタデータ`169.254.169.254`）には取りに行かず、リダイレクトの先も同じく検査します
- 本文は2 MBまでしか読みません

```json
{
  "tools": {
    "web_fetch": {"enabled": true, "confirm": "first-use", "allow_private_hosts": false, "max_bytes": 2000000}
  }
}
```

`confirm`は`first-use`（既定）/ `always`（毎回）/ `never`（確認なし）。手元のサーバを読ませるときだけ`allow_private_hosts: true`にします。取りに行く先を絞るときは`allowed_hosts`にホストを並べます（例: `["docs.python.org", "example.com"]`）。並べたホストとそのサブドメインにだけ、リダイレクトの先も含めて取りに行きます。空のリスト（既定）なら、公開されている宛先はどこでも取りに行きます。許可リストと私有アドレスの拒否は`web_fetch`だけに効き、bashの`curl`などは制限されません（ルール・モード・前の`a`で許可していなければ、ほかのコマンドと同じく確認します）。URLを名指しした許可（`.satsuma/policy.md`の`## Allow`に`- web_fetch when url glob: https://docs.python.org/*`）は確認なしで通ります。

## 任意の機能

**作業場所の索引（RAG）**: コードを小分けにして埋め込み、SQLiteのベクトル索引（`.satsuma/rag.db`）に入れると、モデルが`rag_search`ツールで意味から検索できるようになります（索引があるときだけ使えます）。

```bash
satsumaestro rag ingest                     # 作業ディレクトリを索引にする（再実行は差分だけ）
satsumaestro rag search "認証はどこで行われる?"
satsumaestro rag stats
```

埋め込みはローカルのOllama（既定`bge-m3`。`ollama pull bge-m3`）で完結します。`SATSUMA_EMBED_BASE_URL` /
`SATSUMA_EMBED_MODEL`で切り替えられ、埋め込み先に届かなくても会話は止まらず、`rag_search`がエラーを返すだけです。

**コード知能（LSP）**: 言語サーバがPATHにあると、`lsp`ツールで診断・定義へのジャンプ・参照の列挙・hoverなどを使えます（Pythonは`pyright-langserver`か`pylsp`、TypeScript/JavaScriptは`typescript-language-server`、Goは`gopls`）。見つかったかは`satsumaestro doctor`の`lsp`行で確かめられます。任意のサーバは`lsp.servers`で指定できます（例:
`{"lsp": {"servers": {"python": ["uvx", "--from", "python-lsp-server[pyflakes]", "pylsp"]}}}`）。言語サーバは作業場所のファイルを読んで動く別のプログラムなので、言語ごとに最初に起動する前に確認します（セッションで1回。非対話では拒否）。確認を省くなら`{"lsp": {"confirm_start": false}}`。

**MCPサーバ**: 設定の`mcp_servers`に足し、`satsumaestro mcp list`で確かめます。

```json
{"mcp_servers": {"files": {"transport": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]}}}
```

`transport`は`stdio`（`command`・`args`・`env`）か`streamable-http`（`url`）です。MCPサーバのツールも、組み込みのツールと同じ権限の確認を通り、`.satsuma/policy.md`の`## Allow`で名指ししない限り、呼ぶたびに確認します。

**スキル**: 繰り返す作業の手順を`<名前>/SKILL.md`に書き、`.satsuma/skills/`・`.claude/skills/`（Claude Codeと同じ置き場所）・`~/.satsuma/skills/`のどれかに置きます。モデルはスキルの一覧を見て、作業に合うものを`skill`ツールで読み込みます。

## 別のマシンのOllamaを使う

接続先はすべて設定と環境変数で決まるので、SATSUMAESTROとOllamaを別のマシンで動かせます。

**クライアント側（SATSUMAESTRO）**: `.env`やシェルで、各URLを相手のマシンへ向けます。

```bash
OLLAMA_HOST=http://192.168.x.x:11434                 # メインのモデル（/v1 は自動で補う）
SATSUMA_EMBED_BASE_URL=http://192.168.x.x:11434/v1   # RAG の埋め込み（使う場合のみ）
SATSUMA_WEB_SEARCH_BASE_URL=http://192.168.x.x:8080  # SearXNG（使う場合のみ）
```

- メインのモデルの接続先は、`provider.base_url`（設定）→ `OLLAMA_HOST` → `OPENAI_BASE_URL`の順に優先します
- `.env`の`OLLAMA_*`（空の値を除く）は、シェルの環境変数より優先されます。起動時に接続先の`/api/tags`へ届くかを確かめ、届かなければ`prompt`は接続先を示してすぐ止まり、REPLは同じ文を出して開きます
- keep_alive・文脈の長さの整合などのOllama固有の機能は、「ポート11434」か「`OLLAMA_HOST`と一致」で有効になります。リバースプロキシの後ろで`OLLAMA_HOST`を使わない構成では、`provider.ollama.detect: "on"`にしてください

**サーバ側（Ollama）**: Ollamaは既定で`127.0.0.1:11434`しかlistenしません。ほかのマシンから使うには、サーバ側で`OLLAMA_HOST=0.0.0.0:11434`を設定して起動し直します。

> **セキュリティ**: OllamaにもSearXNGにも認証はありません。`0.0.0.0`で公開すると、同じネットワークの誰でも使える状態になります。信頼できるLANの中に限るか、SSHトンネルかVPN越しに使い、インターネットへ直接は公開しないでください。

## LM Studioで使う

LM Studioでサーバを起動し（Developerのタブか`lms server start`）、接続先とモデルを`~/.satsuma/settings.json`に書きます。モデル名は`lms ls`に出る名前です。

```json
{"provider": {"base_url": "http://localhost:1234/v1", "default_model": "openai/gpt-oss-20b"}}
```

**先に窓を大きくする**: LM Studioの既定の窓（4K〜8Kのことが多い）では足りません。始める前に、My ModelsでモデルのContext Lengthを32768以上にするか、自分で読み込みます。

```bash
lms load openai/gpt-oss-20b --context-length 32768
```

SATSUMAESTROは読み込まれたモデルの窓に合わせて履歴を畳み、窓が小さいときは上のコマンドを案内します。REPLを閉じると、SATSUMAESTROが読み込ませたモデルだけを降ろします（自分で読み込んだモデルは残ります）。

設定（`provider.local`）:

- `server`: `lmstudio`で種類を固定（ローカルに見えないホスト名のとき）、`generic`で汎用のOpenAI互換として扱う
- `unload_on_exit`: `false`で終了時に降ろさない
- `ttl`: 読み込ませたモデルを置いておく時間（例`"30m"`）

LM Studioで認証を有効にしたときは、APIトークンを`LM_API_TOKEN`に入れます。

RAGの埋め込みにLM Studioを使うなら、`SATSUMA_EMBED_BASE_URL=http://localhost:1234/v1`と`SATSUMA_EMBED_MODEL=text-embedding-nomic-embed-text-v1.5`を設定します。

## llama.cppで使う

`llama-server`を窓32768以上で起動し、接続先とモデルを`~/.satsuma/settings.json`に書きます。

```bash
llama-server -m gpt-oss-20b.gguf -c 32768
```

```json
{"provider": {"base_url": "http://127.0.0.1:9931/v1", "default_model": "gpt-oss-20b"}}
```

- `--parallel N`を付けると、1つの要求に使える窓は`-c`のN分の1になります（`--kv-unified`を付けたときを除く）
- router mode（`--models-dir`）では、REPLを閉じるとSATSUMAESTROが読み込ませたモデルを降ろします
- チャットテンプレートがツールに対応していないモデルには、`--chat-template-file`で渡します
- `--api-key`を付けたときは、同じ鍵を`LLAMA_API_KEY`に入れます

## 貢献・セキュリティ・ライセンス

- **貢献**: [CONTRIBUTING.md](CONTRIBUTING.md)（開発の準備・テスト・DCOの署名。英語）と[行動規範](CODE_OF_CONDUCT.md)をご覧ください
- **セキュリティ**: 脆弱性は[SECURITY.md](SECURITY.md)の手順で非公開に報告してください
- **変更履歴**: [CHANGELOG.md](CHANGELOG.md)
- **ライセンス**: SATSUMAESTROは[Apache License 2.0](LICENSE)で公開しています。テストと評価に含めた第三者の素材の表示は[NOTICE](NOTICE)にまとめています
- **商標**: SATSUMAESTROはKATO IT, LLCの商標です（出願中）。名前の使い方は[TRADEMARK.md](TRADEMARK.md)をご覧ください
- **公式の配布元**: 公式のリポジトリと配布元は<https://github.com/KATOI-T/SATSUMAESTRO>・PyPIの`satsumaestro`（<https://pypi.org/project/satsumaestro/>）・Homebrewのtap `katoi-t/tap`（<https://github.com/KATOI-T/homebrew-tap>）だけです。ほかの場所の写しは私たちが管理するものではありません

SATSUMAESTROはAnthropicともOpenAIとも無関係です。ほかのツール向けの指示ファイル（Claude Codeの`CLAUDE.md`、OpenAI Codexなどの`AGENTS.md`）をそのまま読め、`<system-reminder>`タグなどClaude Codeの慣習の一部とも互換です。記載の製品名は、それぞれの持ち主の商標です。
