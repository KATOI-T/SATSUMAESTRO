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

Windowsが`satsumaestro.exe`や`stro.exe`の起動をアプリケーション制御のポリシーで止めるときは、[Smart App Control](#smart-app-control)をご覧ください。

Windowsで違うところ:

- Git for Windowsを既定でない場所に入れたときは、`SATSUMA_GIT_BASH_PATH`（環境変数か`.env`）に、その入れ先の`bin\bash.exe`のフルパスを設定します
- モデルには、コマンドはGit Bashで動き、パスは`/`で区切ると伝えます。Git Bashでは`C:\Users\me`は`/c/Users/me`です。ファイル系のツールはどちらの形も受け付けます
- フックのコマンドにWindowsのパスを書くときは、`/`区切り（`C:/Users/me/check.py`）にするか引用符で囲みます。引用符の無いパスの`\`はbashが取り除きます
- bashのコマンドとそれが起こしたプロセスは、1つのJob Objectの中で動きます。時間切れ・Ctrl+C・バックグラウンドのコマンドの停止で、全部が止まります
- ほかのシェルを動かすコマンド（`cmd`・`powershell`・`wsl`・`start`など）と、Windowsのシステムの状態を変えるコマンド（`reg`・`taskkill`・`icacls`・`robocopy`・`attrib`など）は、`danger-full-access`でも毎回確認します。`read-only`のモードでは動かさず、`a`で覚えることもできません。どちらも決まった名前の一覧で見分けるので、一覧にないWindowsのコマンドは、ほかのコマンドと同じ扱いです
- Gitの入れ先のフォルダと、`C:\Windows`・`C:\Program Files`・`C:\ProgramData`の下にある物の削除は、ファイル系のツールからでも、bashの`rm`・`rmdir`・`unlink`・`find -delete`からでも断ります。この検査は、確認して許可したほかのシェル（`cmd`など）の中までは見ないので、その中のコマンドはこれらを消せます
- ファイル系のツールは、Windowsが別の物として読む名前を断ります。代替データストリーム（`a.txt:s`）・予約名（`NUL`・`CON`など）・末尾がドットか空白の名前です
- 端末は、ユーザーのフォルダで開くとは限りません。たとえば、管理者として開いたPowerShellは`C:\Windows\System32`で始まります。SATSUMAESTROは起動したフォルダを作業場所にするので、先に`cd`で作業するフォルダへ移ります。書き込めないフォルダでは、セッションを保存できないと知らせて動き続けますが、その会話は終了した後に再開できません

#### Smart App Control

Windows 11のSmart App Controlは、署名の無いプログラムを止めます。`satsumaestro.exe`・`satsuma.exe`・`stro.exe`は、`uv tool install`が手元で書く小さな起動用のファイルで、署名がありません。そのため、Smart App Controlがオンだとコマンドが動きません:

```
Program 'stro.exe' failed to run: ... This file was blocked by an application control policy.
```

Smart App Controlには、オフ・オン・評価モードがあります。評価モードでは、Windowsが後で自らオンにすることがあり、それまで動いたコマンドが止まることがあります。状態は`satsumaestro doctor`のsmart app controlの行で見られます（Windowsセキュリティのアプリでも見られます）。起動用のファイルに`Get-AuthenticodeSignature "$env:USERPROFILE\.local\bin\stro.exe"`を回すと`NotSigned`と出ます。

Smart App ControlがオンのままSATSUMAESTROを使うには:

1. python.orgのPythonで入れます。uvが自動で入れるPythonも署名が無く、Smart App Controlに止められます
   ```powershell
   winget install --id Python.Python.3.13 -e
   ```
   端末を開き直してから:
   ```powershell
   uv tool install --reinstall --no-managed-python --python 3.13 satsumaestro
   ```
2. `.exe`の起動用のファイルより先に、`.cmd`の起動用のファイルを置きます。SATSUMAESTROのPythonから動かすので、`.exe`が止められていても使えます
   ```powershell
   & "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro install-launcher
   ```
   `%LOCALAPPDATA%\satsumaestro\bin`に`satsumaestro.cmd`・`satsuma.cmd`・`stro.cmd`を書き、そのフォルダを利用者の`PATH`の先頭に置きます。端末を開き直すと、PowerShellでもcmdでも`satsumaestro`・`satsuma`・`stro`で起動します。`uv tool upgrade satsumaestro`の後もそのまま使えます
3. `satsumaestro doctor`を回します。smart app controlの行のほか、launcherの行に各コマンドが起動するファイルとその署名、pythonの行にPythonの署名が出ます。止められそうなときは、どうすればよいかも出ます

システムの`PATH`のフォルダに同じ名前のファイルがあると、そちらが先に起動します。そのときは`install-launcher`がそう伝えるので、そのフォルダをシステムの`PATH`から外すか、`.cmd`の付いた名前（例: `stro.cmd`）で起動してください。

`.cmd`の起動用のファイルはcmdを通るので、限界が2つあります:

- 引数は、SATSUMAESTROより先にcmdが読みます。空白・日本語・1つだけの`%`はそのまま渡りますが、`&`と`|`はコマンドを分け、`^`は消え、2つの`%`で挟んだ変数の名前（`%OS%`など）はその値に替わります。PowerShellは空白のある引数にしか引用符を付けないので、`stro --cwd C:\R&D`は`D`を別のコマンドとして動かします。こうした引数を渡すときは、`stro`の代わりに`& "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro`を使ってください
- そのセッションで一度でもCtrl+Cを押すと、SATSUMAESTROが終わった後にcmdが`バッチ ジョブを終了しますか (Y/N)?`と聞きます。SATSUMAESTROはもう終わっているので、`N`と答えれば元のプロンプトに戻ります

起動用のファイルと`PATH`の項目を外すには、次の長い形で回します。`stro`から回しても外せますが、動いている`stro.cmd`が消えるので、cmdがエラーを出して終了コード1で終わります。

```powershell
& "$(uv tool dir)\satsumaestro\Scripts\python.exe" -m satsumaestro install-launcher --remove
```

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
