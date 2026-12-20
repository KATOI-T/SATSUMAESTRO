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

SATSUMAESTROは、CLIで動作するコーディングハーネスです。コードを読み、ファイルを書き換え、コマンドを実行して、頼まれた変更を仕上げます。ツールを動かす前には、毎回権限を確かめます。ローカルLLM（Ollama・LM Studio・llama.cpp）と[対象のクラウドLLM](docs/providers.ja.md#プロバイダ)で動きます。

- **ローカルLLMを前提に設計しました。** ハーネスに渡す指示や生成結果を外部に漏らすことなく、ローカルで完結できます。
- **SWE-bench Verifiedの評価結果です。** ローカルのモデル（gpt-oss:120b・推論の段階はmedium）で全500題を解かせると、SATSUMAESTRO 0.5.5.1は246題（49.2%）に合格しました。
- **少ないトークンで解きます。** 同じモデル（gpt-oss:120b）でAider Polyglotの全225題を解かせると、合格はOpenCodeとほぼ同じ212題（OpenCodeは219題）で、合格1題あたりのトークンは約半分（10.4万対22.1万）でした。
- **任せる範囲は、自分で決めます。** 規則はMarkdownのファイル1つ（`.satsuma/policy.md`）に書きます。既定では、作業場所の中の書き込みは確認なしで進み、読み取りだけでないbashのコマンドとファイルの削除は確認します。

※推奨モデルは[こちら](docs/models.ja.md#モデルの選び方)から参照できます

<p align="center">
  <img alt="ターミナルのSATSUMAESTRO（gpt-oss:120b）。stats.pyのmedianが並べ替えずに真ん中の値を返すのを直し、python test_stats.pyで確かめるよう頼むと、stats.pyを読み、medianが入力を並べ替えるよう編集し、test_stats.pyを読み、許可を得てテストを実行して通過を確かめる。" src="docs/images/repl.ja.gif" />
</p>

## ほかのツールとの比較

同じモデル（gpt-oss:120b）・同じ条件で、Aider Polyglotの全225題をハーネスごとに解かせた結果です。

OpenCodeと比べて、正答率と速度はほぼ同等で、トークンの消費量は約半分という結果でした。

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

## 入れ方

```bash
uv tool install satsumaestro
```

または

```bash
brew install katoi-t/tap/satsumaestro
```

詳細は[動作環境と入れ方](docs/install.ja.md)にあります。

## 使い始める

接続先のサーバとモデルを`~/.satsuma/settings.json`に書きます。

ローカル環境のOllamaを使用する場合：

```json
{
  "provider": {
    "base_url": "http://localhost:11434/v1",
    "default_model": "gpt-oss:20b"
  }
}
```

作業するフォルダで起動します。

```bash
stro
```

`satsumaestro`や`satsuma`でも起動できます。

モデルの文脈の窓は16Kトークン以上が必要です。窓の決め方は[モデルと文脈の窓](docs/models.ja.md)に、LM Studioなどのサーバと、クラウドLLMの設定は[サーバとプロバイダ](docs/providers.ja.md)にあります。

起動した後は、Shift+Tabで2つのモードを切り替えられます。

- **code**（既定）: 作業場所のファイルを読み、書き換えます。読み取りだけでないbashのコマンドと、ファイルの削除は確認します
- **plan**: 読むことと計画ファイルを書くことだけをし、作る前に計画の承認を求めます

## 詳しい使い方

- [動作環境と入れ方](docs/install.ja.md): 対応する環境、uv・Homebrew・pipx・pip・GitHubのソースからの入れ方、更新、Windows
- [モデルと文脈の窓](docs/models.ja.md): Ollamaで始める手順、モデルの選び方、文脈の窓の決め方
- [REPLの使い方](docs/repl.ja.md): コマンド・入力欄・モード・言語・画面の表示
- [サーバとプロバイダ](docs/providers.ja.md): Ollama・LM Studio・llama.cpp・クラウドのプロバイダ、別のマシンのサーバ
- [設定](docs/settings.ja.md): 設定のファイルと信頼、指示ファイル、Web検索とWeb取得、任意の機能（RAG・LSP・MCP・スキル）
- [権限と安全](docs/permissions.ja.md): 権限ポリシー・確認カード・jail・秘密ファイル・サンドボックスの限界

## プロジェクトについて

- **ライセンス**: SATSUMAESTROは[Apache License 2.0](LICENSE)で公開しています。テストと評価に含めた第三者の素材の表示は[NOTICE](NOTICE)にまとめています
- **商標**: SATSUMAESTROはKATO IT, LLCの商標です（出願中）。名前の使い方は[TRADEMARK.md](TRADEMARK.md)をご覧ください
- **公式の配布元**: 公式のリポジトリと配布元は<https://github.com/KATOI-T/SATSUMAESTRO>・PyPIの`satsumaestro`（<https://pypi.org/project/satsumaestro/>）・Homebrewのtap `katoi-t/tap`（<https://github.com/KATOI-T/homebrew-tap>）だけです。ほかの場所の写しは私たちが管理するものではありません
- **変更履歴**: [CHANGELOG.md](CHANGELOG.md)
- **セキュリティ**: 脆弱性は[SECURITY.md](SECURITY.md)の手順で非公開に報告してください
- **貢献**: [CONTRIBUTING.md](CONTRIBUTING.md)（開発の準備・テスト・DCOの署名。英語）と[行動規範](CODE_OF_CONDUCT.md)をご覧ください
