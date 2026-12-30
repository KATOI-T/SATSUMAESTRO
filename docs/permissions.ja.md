# 権限と安全

[English](permissions.md) | 日本語

既定の権限モードは`workspace-write`で、読み取り系のツールと作業場所の中への書き込みは確認なしで動き、bashのコマンドと削除は確認が必要です。`repl`（対話）は確認カード（`許可しますか？ [y=許可 / n=拒否 / a=永続許可 / d=詳細]:`）を出し、`prompt`（非対話）は確認が必要なツールを自動で拒否します（入力待ちで止まらないため）。拒否した呼び出しの結果で、承認が要るがこの実行では聞けないことをモデルに伝え、動かせなかった物を返事に書かせます。

権限は`.satsuma/policy.md`の1ファイル（Deny・Ask・Allowの規則と基準のモード）で設計できます。[`.satsuma/policy.md.example`](../.satsuma/policy.md.example)から始めてください。ファイルが無ければ既定のモードで動きます。`path`の規則は、作業ディレクトリから解決した形のパスと照らします。`./src/a.py`・`lib/../src/a.py`・絶対パスのどれで書かれても`src/a.py`の規則に当たり、リンクは先を辿り、作業ディレクトリの外のパスは絶対パスのままです。DenyとAskの規則は、書かれたままの形でも、大文字と小文字を区別しない読み方でも照らします。`*`か`bash`の`path`の規則は、確認なしで動くbash（下を参照）にも効きます。そのコマンドが開くファイルかディレクトリがDenyの規則に当たれば拒否し、Askの規則に当たれば確認になります。ほかのbashのコマンドはパスを読まないので、`command`の規則で止めてください。`danger-full-access`では、bashはこの照らし合わせなしで動きます。`path`の規則は、ツールやコマンドが名指ししたパスと照らし、たどった先のファイルとは照らしません。ディレクトリを指した`grep_search`や、`git grep`・`git diff`・`git log -p`は、拒否したパスの下のファイルの中身を出すことがあります。`a`で覚えたbashのコマンドは、この照らし合わせなしで動きます（Denyの規則を書く前に覚えたものや、Askの規則を示したカードで覚えたもの）。`.satsuma/memory.md`か`~/.satsuma/memory.md`からその行を消し、REPLを起動し直してください。動いているREPLは、覚えたコマンドを持ち続けます。

**既定で確認なしに動くもの**

- 読み取り系のツール: `read_file`・`glob_search`・`list_directory`・`grep_search`・`rag_search`
- 作業場所の中への書き込み: `write_file`・`edit_file`・`append_file`・`notebook_edit`（秘密ファイルとSATSUMAESTRO自身の設定ファイルは確認になります。下を参照）
- 証明可能に読み取りだけのbash（`ls`・`cat`・`head`・`grep <file>`・`find`・`git status`・`git log`・`git diff`など）。次のものは確認（非対話では拒否）になります: 書き込み・リダイレクト（`>`）・`$`を含む変数展開・環境変数の前置（`FOO=1 cmd`）・作業場所の外のパス（`/etc/hosts`、`~/`）・動かないことがある`cd`（リダイレクトを付けたもの、`&&`の後ろにあり後に`;`か`||`が続くもの）・秘密ファイル・再帰検索（`grep -r` / `rg`）・`grep`や`rg`の検索語の位置で2つ以上の名前に合うグロブ。グロブは、シェルが展開しうる名前のすべてについて確かめます。`.satsuma/policy.md`のDeny / Askの規則が常に優先されます（これらのコマンドが開くファイルに対する`path`の規則も含みます）。無効にするなら`"permission": {"bash_auto_allow": "off"}`
- この形で読み取りだけと読んだgitには、`safe.bareRepository=explicit`と`core.fsmonitor=false`を重ね、作業ディレクトリに置かれたbareリポジトリを暗黙には開きません。`path`の規則や秘密ファイルのカードで許可したときと、`a`で覚えて動くときも同じです

**秘密ファイル**（`.env`・`.env.*`・`*.pem`・`*.key`・`.ssh/`など）: ファイルのツール（`read_file`・`edit_file`・`write_file`・`append_file`・`notebook_edit`）は、ほかで読み書きを許していても、秘密ファイルを指すときは確認になります（非対話では拒否）。`grep_search`は秘密ファイルを読まずに飛ばし、飛ばしたファイルを1行で書きます。`rag ingest`も索引に入れません。確認なしで読ませたいファイルは、`.satsuma/policy.md`の`## Allow`に`- read_file when path glob: .env`のようにパスを名指しして書くか、確認カードで`a`を選びます。`"permission": {"secret_access": "deny"}`で確認でなく拒否になります。

**SATSUMAESTRO自身の設定**: `.satsuma.json`と`.env`への書き込みは、どの権限モードでも、`## Allow`にパスを名指ししていても、必ず確認になります。`a`では覚えられません（非対話では拒否）。これらのファイルに書くbashも同じです。

**bashからのSATSUMAESTROの起動**: bashのツールからSATSUMAESTROをもう1つ起動すること（`satsumaestro`・`satsuma`・`stro`・`python -m satsumaestro`）は、どの権限モードでも断り、利用者も許可できません。bashのツールが動かすコマンドには、SATSUMAESTROのプロセスの番号を`SATSUMA_AGENT_PID`で渡します。その番号のプロセスが動いている間に、パイプ・スクリプト・`make`・ほかのプログラムを通して起動されたSATSUMAESTROは、起動の時に終了コード2で止まります。値を読む形（`$SATSUMA_AGENT_PID`）のほかで`SATSUMA_AGENT_PID`の名前を書いたコマンド（`unset SATSUMA_AGENT_PID`など）と、`ssh`・`su`・`runuser`・`script`・`tmux`・`screen`・`watch`に渡したコマンドとヒアドキュメントの中のSATSUMAESTROの起動も断ります。フック・LSPサーバ・MCPサーバにはこの名前を渡しません。`env -i`や`sudo`などで環境を消してから起動したSATSUMAESTROは止まらず、`ssh`・`tmux`・`screen`がファイルから読むコマンド（sshの設定ファイルの`RemoteCommand`など）は読みません。bashのツールが始めたtmuxのセッションなど、自分の端末でSATSUMAESTROがこの形で止まるときは、別の端末から起動するか、その端末で先に`unset SATSUMA_AGENT_PID`を実行します。

**webやMCPの内容の後**: `"permission": {"confirm_after_external": true}`にすると、ターンの中で`web_fetch`・`web_search`・MCPのツールが内容を返した後は、そのターンの残りで、ファイルの書き込み・bash・MCPのツール・サブエージェント・さらなるwebへの問い合わせが確認になります。ルール・モード・前の`a`で許可していても確認です（非対話では拒否）。読むだけと確かめられるbashと、`tools.web_fetch.allowed_hosts`にあるホストへの`web_fetch`は、確認なしのままです。サブエージェントがそのターンに読んだ内容も数えます。サブエージェントは確認を出せないので、外の内容の後に動き出したサブエージェントでは、これらは拒否になります。次の発言で元に戻ります。既定はオフです。

**サンドボックスの限界**: bashは作業場所を作業ディレクトリにして動き、リダイレクトの先は作業場所の中に限られます。OSのレベルの隔離（namespace・seccomp）はしません。bashの検証は補助の警告の層で、最後の守りは作業場所の制限（jail）と権限ポリシーです。

**鍵と記録**: SATSUMAESTROが読むプロバイダの鍵（`ANTHROPIC_API_KEY`・`OPENAI_API_KEY`・`XAI_API_KEY`・`SATSUMA_EMBED_API_KEY`・`LM_API_TOKEN`・`LLAMA_API_KEY`）と`*_API_KEY`に合う名前は、子プロセス（bash・フック・LSPサーバ）の環境から外します（`sandbox.env_strip` / `sandbox.env_keep`で調整）。`sandbox.env_mode`を`allow-list`にすると、子プロセスには基本の名前（`PATH`・`HOME`・`USER`・`LOGNAME`・`SHELL`・`TERM`・`COLORTERM`・`LANG`・`LANGUAGE`・`LC_*`・`TZ`・`TMPDIR`・`TMP`・`TEMP`・`XDG_*`とWindowsのシステムの名前）と`sandbox.env_keep`の名前（`SSH_AUTH_SOCK`・プロキシなど）だけを渡します。`config show`は`mcp_servers.*.env`の値を伏せます。セッションの記録（`.satsuma/sessions/`）は、上の鍵の値・秘密らしい名前に渡した値（`API_KEY=…`・`password: …`など）・`Authorization:`のヘッダ・URLのクエリの鍵・鍵の形のトークン（`sk-…`・`ghp_…`など）を`[redacted]`に伏せて保存します。ツールの出力にあるそれ以外の秘密は、そのまま残ります。`redaction.live`を`true`にすると、同じ値を、モデルと画面に渡す前のツールの結果、画面（ツールの行・`/expand`）と確認のカードに出すツールの入力、変更のプレビューでも伏せます（書きかけのツールの引数は流して見せなくなります）。ただしbashのコマンドの中では、秘密らしい名前の後ろにある`$VAR`・`$(…)`などの展開と実行される記号は伏せず、その前後の文字だけを伏せます。実行する内容は変わりませんが、モデルは読んだ鍵を書き写せなくなります。モデルは鍵を`[redacted]`として読むので、鍵のあるファイルを丸ごと書き直すと、ファイルに`[redacted]`が入ることがあります。

**テレメトリー**: SATSUMAESTROは利用状況をどこにも送りません。`telemetry.enabled`（既定で無効）は、`/insights`のためにターンとツールの実行をメモリの中で数えるだけです（`telemetry.jsonl_file`を設定すれば手元のファイルにも書きます）。REPLは1日に1回、PyPI（Homebrewで入れたときはGitHubのtap）に最新の版を聞きます。送るのはUser-AgentのSATSUMAESTROの版だけです。止めるには、設定に`update_check: false`を書くか、`SATSUMA_NO_UPDATE_CHECK=1`を設定します。

脆弱性を見つけたら、[SECURITY.md](../SECURITY.md)（英語）の手順で非公開に報告してください。
