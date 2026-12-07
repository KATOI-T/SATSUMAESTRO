# モデルと文脈の窓

[English](models.md) | 日本語

## Ollamaで始める

1. [Ollama](https://ollama.com)を入れ、メモリに合ったモデルを取得します（[モデルの選び方](#モデルの選び方)）
   ```bash
   ollama pull gpt-oss:20b
   ```
2. モデルの文脈の窓を16Kトークン以上にします（[文脈の窓](#文脈の窓)）
3. Ollamaの場所と使うモデルを`~/.satsuma/settings.json`に書きます
   ```json
   {
     "provider": {
       "base_url": "http://localhost:11434/v1",
       "default_model": "gpt-oss:20b"
     }
   }
   ```
   モデルは必ず書きます（未設定のままだと、`satsumaestro prompt`は何も送らずに止まってサーバのモデルの一覧を出し、REPLは`/model`で選ぶよう案内します）。シェルの`OLLAMA_HOST` / `OLLAMA_MODEL`でも構いません
4. 設定を確かめてから、作業するディレクトリでREPLを起動します
   ```bash
   satsumaestro doctor --probe
   cd your-project
   satsumaestro
   ```
   初めて開くディレクトリでは、信頼するかを聞きます（[設定と信頼](settings.ja.md#設定と信頼)）。初めてREPLを起動したときは、画面の言語を聞きます

## モデルの選び方

メモリの帯ごとに2つまで挙げます。1つ目はgpt-oss（16 GBと36-64 GBの帯はQwen）、2つ目はQwenの系統です。どれも`ollama pull`できる公式の名前です。

| メモリ（Macの例） | 1つ目 | 2つ目 |
|---|---|---|
| 16 GB（16・18 GB） | `qwen3:8b`・窓16K | — |
| 24-32 GB（24・32 GB） | `gpt-oss:20b`・窓32K | `qwen3:14b`・窓16K |
| 36-64 GB（36・48・64 GB） | `qwen3.8:27b`・窓32K | `qwen3-coder:30b`・窓32K |
| 96 GB以上 | `gpt-oss:120b`・窓128K | `qwen3-coder-next:q4_K_M`・窓256K |

- 窓は、重みとKVキャッシュ（Ollamaの既定のf16）が、GPUに使える量に収まるいちばん大きな値です。macOSがGPUに使わせるのは本体のメモリの2/3〜3/4で、16 GBで約11 GB・32 GBで約21 GB・36 GBで約27 GB・48 GBで約36 GBです
- 16 GBが1つだけなのは、`gpt-oss:20b`がM2 Air（16 GB）で落ち、`qwen3:14b`も窓8Kで約10.8 GBと枠をわずかに超えるためです
- 36-64 GBの窓32Kは、Ollamaがこの帯のGPUで使う既定と同じなので、窓の設定を変えずに使えます。48 GB以上は64Kにしても収まりますが、精度の差は測っていません
- `qwen3:14b`の16K・`qwen3-coder:30b`と`qwen3.8:27b`の32Kは、開発機での計算の目安です（24〜64 GBの実機では確かめていません）

## 文脈の窓

文脈の窓（Ollamaの`num_ctx`）が小さいと、書き込みのたびに履歴を畳むことになり、精度が落ちます。窓は次の順で決まります。

1. Modelfileの`PARAMETER num_ctx`（あればこれ）
2. サーバの既定`OLLAMA_CONTEXT_LENGTH`（未設定ならOllamaの既定。小さいことが多い）

窓の内訳は、`satsumaestro doctor --probe`の`context window`の行で見られます（REPLの`/model`でモデルを替えたときにも出ます）。

```
文脈の窓 16,384 トークン（Modelfile の num_ctx）: 最初の要求 約 3,754・会話に使える量 約 9,353（13,107 から履歴を畳む）
```

- **最初の要求**: 毎回送るsystem prompt・指示ファイル・ツール定義。窓の小さいモデルでは指示ファイルを窓の1/8までに切ります
- **会話に使える量**: 圧縮の閾値（窓の8割）から最初の要求を引いた残り。依頼・読んだファイル・書いた本文に使えます
- 会話に使える量が最初の要求の2倍に届かないと、REPLの起動時に窓を広げる案内が出ます（8Kのモデルなど）

窓を広げるには、次の3通りのどれかにします（窓を広げるとメモリを多く使います。読み込んだ後の大きさは`ollama ps`で見られます）。

- **Ollamaのアプリ**: SettingsのContext lengthを動かす
- **`ollama serve`（Homebrewなど）**: 環境変数`OLLAMA_CONTEXT_LENGTH`でサーバの既定を変える
- **モデルごと**: Modelfileの`PARAMETER num_ctx`で、窓を決めた版を作る

```bash
OLLAMA_CONTEXT_LENGTH=16384 ollama serve            # その場で起動するとき
launchctl setenv OLLAMA_CONTEXT_LENGTH 16384 && brew services restart ollama   # brew のサービスのとき
```

```
# Modelfile（モデルごとに決める）。ollama create gpt-oss:20b-ctx16k -f Modelfile で作る
FROM gpt-oss:20b
PARAMETER num_ctx 16384
```

参考: Ollamaの文書の[Context length](https://docs.ollama.com/context-length)（窓の変え方）
