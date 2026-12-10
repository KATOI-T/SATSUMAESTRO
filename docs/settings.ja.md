# 設定

[English](settings.md) | 日本語

## 設定と信頼

設定は次の順に重ね（後勝ち）、明示値の無い項目だけを`.env`と環境変数で補います。

1. `~/.satsuma/settings.json`（ユーザー設定。置き場所は`SATSUMA_CONFIG_HOME`で変えられる）
2. `.satsuma.json`
3. `.satsuma/settings.json`
4. `.satsuma/settings.local.json`

ただし、最後に選んだプロバイダとモデル（ユーザー設定の`provider.kind`・`provider.base_url`・`provider.default_model`）は、2〜4より優先します。

2〜4・`.env`・`.satsuma/memory.md`・スキルの置き場所は、作業ディレクトリからgitの根まで（gitの外なら作業ディレクトリだけ）を探し、いちばん近いものを使います。`.satsuma/policy.md`は重ねます。gitの根から作業ディレクトリまでのすべての`policy.md`の規則が効くので、根のDenyはサブディレクトリでも効きます。基準のモードは、`mode:`を書いたいちばん近いファイルのものです。

`.env`の値はプロセスの環境に書かれるので、bash・フック・LSPサーバにも見えます。`dotenv.into_environ`を`false`にすると、SATSUMAESTROの設定と鍵にだけ使います。このとき、プロキシの設定などライブラリが自分で読む値は、シェルで設定したときだけ効きます。

1〜4と`.env`はBOMなしのUTF-8で保存してください。起動時に、在るのに読めないとき（読む権限が無い・`.satsuma`フォルダを開けない・UTF-8でない。Windows PowerShell 5.1の`>`で書いたファイルはUTF-16になります）は、その設定を読まずに始めるのではなく、ファイルと理由を示して止まります。すでに動いているREPLは、途中で読めなくなっても止まらず、次のターンはそれまでに読んだ設定のまま始まります。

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

SATSUMAESTROはAnthropicともOpenAIとも無関係です。ほかのツール向けの指示ファイル（Claude Codeの`CLAUDE.md`、OpenAI Codexなどの`AGENTS.md`）をそのまま読め、`<system-reminder>`タグなどClaude Codeの慣習の一部とも互換です。記載の製品名は、それぞれの持ち主の商標です。

## Web検索とWeb取得

どちらも**既定で無効**で、モデルにツールとして見せません。設定は`tools`の下に書きます（`tools.web_search`と`tools.web_fetch`）。0.5のように最上位に書いた設定（`web_search`と`web_fetch`）も当面は読み、起動時にそのファイルを示して知らせます。

**Web検索**（`web_search`）は、モデルが組み立てた検索語を第三者のサービスへ送るので、使う人が検索先を選びます。おすすめは[SearXNG](https://github.com/searxng/searxng)の自前ホストです。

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

SearXNGのDockerの設定はリポジトリの[`docker/`](../docker)にあります（cloneの中で`make searxng-up`）。`"provider": "duckduckgo"`も選べますが、DuckDuckGoの非公式のHTML版を使う形で、利用規約とbot判定の対象になり、連続して使うと検索が沈黙することがあります。環境変数`SATSUMA_WEB_SEARCH_PROVIDER` / `SATSUMA_WEB_SEARCH_BASE_URL`でも設定できます。

**Web取得**（`web_fetch`）は、URLのページを読みます。`{"tools": {"web_fetch": {"enabled": true}}}`（または`SATSUMA_WEB_FETCH_ENABLED=true`）で有効にします。有効にしたとき:

- セッションで最初の取得の前に、宛先のホストを示して確認します（非対話では拒否）
- 公開されていない宛先（`localhost`・`10.x` / `192.168.x`などの私有アドレス・クラウドのメタデータ`169.254.169.254`）には取りに行かず、リダイレクトの先も同じく検査します
- 本文は2 MBまでしか読みません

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

`transport`は`stdio`（`command`・`args`・`env`）か`streamable-http`（`url`）です。MCPサーバのツールも、組み込みのツールと同じ権限の確認を通り、`.satsuma/policy.md`の`## Allow`で名指ししない限り、呼ぶたびに確認します。

**スキル**: 繰り返す作業の手順を`<名前>/SKILL.md`に書き、`.satsuma/skills/`・`.claude/skills/`（Claude Codeと同じ置き場所）・`~/.satsuma/skills/`のどれかに置きます。モデルはスキルの一覧を見て、作業に合うものを`skill`ツールで読み込みます。
