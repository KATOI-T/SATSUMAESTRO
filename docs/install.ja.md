# 動作環境と入れ方

[English](install.md) | 日本語

## 動作環境

- macOS・Linux・Windows 10か11（x64）と[Git for Windows](https://gitforwindows.org/)（[Windows](#windows)）。WindowsではWSL2の中でも使えます
- Python 3.12以上（無ければ`uv`が入れます）
- **tool callingに対応したモデル**（Ollamaかほかのプロバイダ。[プロバイダ](providers.ja.md#プロバイダ)）。toolの呼び出しを本文に書くだけでツールを動かせないモデルでは、生のJSONを回答にせず、はっきりしたエラーで止まります

## 入れ方

次のどれか1つで入れます。`satsumaestro`・`satsuma`・`stro`は同じコマンドで、`satsumaestro --version`で入れた版を確かめられます。

**uv**

```bash
uv tool install satsumaestro
```

削除は`uv tool uninstall satsumaestro`です。[uv](https://docs.astral.sh/uv/)が無ければ`curl -LsSf https://astral.sh/uv/install.sh | sh`で入れます（Windowsでは[Windows](#windows)をご覧ください）。

**Homebrew**（macOSとLinux）

```bash
brew install katoi-t/tap/satsumaestro
```

削除は`brew uninstall satsumaestro`です。macOS 15以降のAppleシリコンのMacでは、ビルド済みのもの（bottle）を入れます。ほかの環境では、入れるときと更新のたびにソースからビルドするので、10分ほどかかります。

**pipx**

```bash
pipx install satsumaestro
```

削除は`pipx uninstall satsumaestro`です。

**pip**（仮想環境の中で）

```bash
pip install satsumaestro
```

削除は`pip uninstall satsumaestro`です。pipで入れた場合、`satsumaestro update`は更新のコマンドを出すだけで、回しません。

**GitHubの最新のソース**

```bash
uv tool install git+https://github.com/KATOI-T/SATSUMAESTRO
```

削除は`uv tool uninstall satsumaestro`です。

### 更新

`satsumaestro update`（`stro update`でも同じ）は、SATSUMAESTROの入れ方を調べ、入っている版と最新の版、その入れ方の更新のコマンドを出し、確かめてから回します（`-y`で問いを飛ばします）。

| 入れ方 | コマンド |
|---|---|
| uv | `uv tool upgrade satsumaestro` |
| pipx | `pipx upgrade satsumaestro` |
| Homebrew | `brew upgrade satsumaestro` |
| pip | `pip install -U satsumaestro`（出すだけで、回しません） |

新しい版が出ていれば、REPLの起動時に操作の案内の下で知らせます。REPLの中の`/update`は版を出すだけで、更新はREPLを出てから回します。

Windowsでは、動いているSATSUMAESTROが自分のファイルを使っているので、`satsumaestro update`はコマンドを出すだけで回しません。ほかの窓のREPLも含め、SATSUMAESTROをすべて終えてから、そのコマンドを回してください。

### Windows

SATSUMAESTROはWindows 10と11（x64）で動きます。ARMのWindowsでは動きません（使っている`sqlite-vec`にARMのWindows向けの配布物がありません）。WSL2の中でも使え、そこではLinuxと同じに動きます（[WSL2の中で使う](#wsl2の中で使う)）。

bashのツールとフックは、[Git for Windows](https://gitforwindows.org/)のGit Bashでコマンドを動かします。先に入れてください。無くてもSATSUMAESTROは起動しますが、コマンドもフックも動かせません。PreToolUseのフックを設定しているときは、ツールの呼び出しがすべて拒否されます。何が見つかったかは`satsumaestro doctor`のshellの行に出ます。今は、PowerShell・cmd・WSLではコマンドを動かしません。

PowerShellで:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
```

`uv`が見つかるように端末を開き直してから:

```powershell
uv tool install satsumaestro
satsumaestro doctor
```

shellの行が`ok`で`Git Bash (…\bin\bash.exe)`なら使えます。`satsumaestro`が見つからなければ、`uv tool update-shell`を回して端末を開き直します。その後は、Windows版のOllamaかほかのプロバイダで[Ollamaで始める](models.ja.md#ollamaで始める)へ進みます。そこでの`~`はユーザーのフォルダなので、設定のファイルは`%USERPROFILE%\.satsuma\settings.json`です。

Windowsで違うところ:

- Git for Windowsを既定でない場所に入れたときは、`SATSUMA_GIT_BASH_PATH`（環境変数か`.env`）に、その入れ先の`bin\bash.exe`のフルパスを設定します
- モデルには、コマンドはGit Bashで動き、パスは`/`で区切ると伝えます。Git Bashでは`C:\Users\me`は`/c/Users/me`です。ファイル系のツールはどちらの形も受け付けます
- フックのコマンドにWindowsのパスを書くときは、`/`区切り（`C:/Users/me/check.py`）にするか引用符で囲みます。引用符の無いパスの`\`はbashが取り除きます
- bashのコマンドとそれが起こしたプロセスは、1つのJob Objectの中で動きます。時間切れ・Ctrl+C・バックグラウンドのコマンドの停止で、全部が止まります
- ほかのシェルを動かすコマンド（`cmd`・`powershell`・`wsl`・`start`など）と、Windowsのシステムの状態を変えるコマンド（`reg`・`taskkill`・`icacls`・`robocopy`・`attrib`など）は、`danger-full-access`でも毎回確認します。`read-only`のモードでは動かさず、`a`で覚えることもできません。どちらも決まった名前の一覧で見分けるので、一覧にないWindowsのコマンドは、ほかのコマンドと同じ扱いです
- Gitの入れ先のフォルダと、`C:\Windows`・`C:\Program Files`・`C:\ProgramData`の下にある物の削除は、ファイル系のツールからでも、bashの`rm`・`rmdir`・`unlink`・`find -delete`からでも断ります。この検査は、確認して許可したほかのシェル（`cmd`など）の中までは見ないので、その中のコマンドはこれらを消せます
- ファイル系のツールは、Windowsが別の物として読む名前を断ります。代替データストリーム（`a.txt:s`）・予約名（`NUL`・`CON`など）・末尾がドットか空白の名前です

#### WSL2の中で使う

1. PowerShellを管理者として開き（「管理者として実行」）、WSL2とUbuntuを入れてWindowsを再起動します
   ```powershell
   wsl --install
   ```
2. 再起動するとUbuntuが開き、Linuxのユーザー名とパスワードを決めるよう求められます。次からはスタートメニューか、PowerShellの`wsl`で起動します。`wsl -l -v`で`VERSION`が`2`なら準備できています
3. Ubuntuの端末で、uvとSATSUMAESTROを入れます
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   source $HOME/.local/bin/env        # または端末を開き直す
   uv tool install satsumaestro
   ```
4. Ollamaを次のどちらかで用意し、[Ollamaで始める](models.ja.md#ollamaで始める)へ進みます
   - **Ubuntuの中に入れる**（いちばん簡単）: `curl -fsSL https://ollama.com/install.sh | sh`。NVIDIAのGPUがあれば、Windows側に最新のNVIDIAのドライバを入れます。WSL2はそれを使うので、Ubuntuの中にGPUのドライバを入れないでください
   - **Windows版のOllamaを使う**: WSL2からWindowsのOllamaへつなぐ設定は、Microsoftの文書[WSLを使用したネットワーク アプリケーションへのアクセス](https://learn.microsoft.com/ja-jp/windows/wsl/networking)をご覧ください
5. 作業するプロジェクトは`/mnt/c/`の下ではなく、Linux側（例: `~/projects`）に置いてください。WSL2からWindowsのファイルを読み書きすると、ずっと遅くなります
