# サーバとプロバイダ

[English](providers.md) | 日本語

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
{
  "provider": {
    "base_url": "http://localhost:1234/v1",
    "default_model": "openai/gpt-oss-20b"
  }
}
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
{
  "provider": {
    "base_url": "http://127.0.0.1:9931/v1",
    "default_model": "gpt-oss-20b"
  }
}
```

- `--parallel N`を付けると、1つの要求に使える窓は`-c`のN分の1になります（`--kv-unified`を付けたときを除く）
- router mode（`--models-dir`）では、REPLを閉じるとSATSUMAESTROが読み込ませたモデルを降ろします
- チャットテンプレートがツールに対応していないモデルには、`--chat-template-file`で渡します
- `--api-key`を付けたときは、同じ鍵を`LLAMA_API_KEY`に入れます
