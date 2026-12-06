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
- [権限と安全](docs/permissions.ja.md)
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

## 貢献・セキュリティ・ライセンス

- **貢献**: [CONTRIBUTING.md](CONTRIBUTING.md)（開発の準備・テスト・DCOの署名。英語）と[行動規範](CODE_OF_CONDUCT.md)をご覧ください
- **セキュリティ**: 脆弱性は[SECURITY.md](SECURITY.md)の手順で非公開に報告してください
- **変更履歴**: [CHANGELOG.md](CHANGELOG.md)
- **ライセンス**: SATSUMAESTROは[Apache License 2.0](LICENSE)で公開しています。テストと評価に含めた第三者の素材の表示は[NOTICE](NOTICE)にまとめています
- **商標**: SATSUMAESTROはKATO IT, LLCの商標です（出願中）。名前の使い方は[TRADEMARK.md](TRADEMARK.md)をご覧ください
- **公式の配布元**: 公式のリポジトリと配布元は<https://github.com/KATOI-T/SATSUMAESTRO>・PyPIの`satsumaestro`（<https://pypi.org/project/satsumaestro/>）・Homebrewのtap `katoi-t/tap`（<https://github.com/KATOI-T/homebrew-tap>）だけです。ほかの場所の写しは私たちが管理するものではありません

SATSUMAESTROはAnthropicともOpenAIとも無関係です。ほかのツール向けの指示ファイル（Claude Codeの`CLAUDE.md`、OpenAI Codexなどの`AGENTS.md`）をそのまま読め、`<system-reminder>`タグなどClaude Codeの慣習の一部とも互換です。記載の製品名は、それぞれの持ち主の商標です。
