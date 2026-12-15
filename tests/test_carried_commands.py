from __future__ import annotations

import pytest

from satsumaestro.security import self_invocation_guard
from satsumaestro.security.command_words import CommandTooComplex
from satsumaestro.security.self_invocation_guard import (
    PROHIBITED_SELF_INVOCATION_PREFIX,
    check_bash,
)


@pytest.mark.parametrize(
    "command",
    [
        "ssh localhost stro repl",
        "ssh -p 22 -i key host 'cd w && satsumaestro prompt hi'",
        "ssh -p22 -tt host stro repl",
        "sudo -u me ssh host stro repl",
        "su me -c 'stro repl'",
        'su - me -c "stro repl"',
        "su -lc 'stro repl' me",
        "su --command='stro repl' me",
        "runuser -u me -- stro repl",
        "runuser -u me -- sh -c 'stro repl'",
        "script -q /dev/null stro repl",
        "script -c 'stro repl' log.txt",
        "tmux new-session -d 'stro repl'",
        "tmux new -d stro repl",
        "tmux -c 'stro repl'",
        "tmux send-keys -t w 'stro repl' Enter",
        "screen -dmS s stro repl",
        "screen -S s -X stuff 'stro repl\\n'",
        "watch -n1 stro repl",
        "watch -x satsumaestro --version",
        "ssh host \"su me -c 'stro repl'\"",
        "ssh localhost -p 22 stro repl",
        "ssh host -tt -l me stro repl",
        "ssh -o 'RemoteCommand=stro repl' localhost",
        "ssh '-oremotecommand stro repl' localhost",
        "ssh localhost -o 'RemoteCommand stro repl'",
        "ssh -o 'RemoteCommand==stro repl' localhost",
        "ssh -o 'RemoteCommand = = stro repl' localhost",
        "ssh -o '\"RemoteCommand\" stro repl' localhost",
        "ssh -o '\"RemoteCommand\"stro repl' localhost",
        "ssh -o 'Remote\"Command\"=stro repl' localhost",
        "ssh -o '\"\"RemoteCommand stro repl' localhost",
        "ssh -o '\"\" RemoteCommand=stro repl' localhost",
        "ssh -o '=RemoteCommand=stro repl' localhost",
        "ssh -o ' = RemoteCommand stro repl' localhost",
        "ssh -o 'ProxyCommand=ssh b stro repl' a",
        "ssh -o 'proxycommand ssh b \"stro repl\"' a",
        "ssh -o 'LocalCommand=ssh b stro repl' -o PermitLocalCommand=yes a",
        "ssh -o 'KnownHostsCommand=ssh b stro repl' a",
        "ssh -o 'ProxyCommand=ssh -W %h:%p -o \"RemoteCommand=stro repl\" b' a",
        "ssh -- localhost -p 'x;stro repl'",
        "ssh -p 22 -- localhost -p 'x;stro repl'",
        "runuser me -c 'stro repl'",
        "su root -- -c 'stro repl'",
        "su -- root -c 'stro repl'",
        "su - root -- -c 'stro repl'",
        "su -- - root -c 'stro repl'",
        "runuser root -- -c 'stro repl'",
        "runuser -l root -- -c 'stro repl'",
        "su u --comm='stro repl'",
        "su --co 'stro repl' u",
        "runuser --us u -- stro repl",
        "script -q --comm 'stro repl' /dev/null",
        "script -t -c 'stro repl' log",
        "script -F log stro repl",
        "script -t 0 log stro repl",
        "watch --int 1 stro repl",
        "watch -dn stro repl",
        "script log.txt -c 'stro repl'",
        "script log.txt env -S 'stro repl'",
        "tmux new -s work -d stro repl",
        "tmux new-session -d -- stro repl",
        "tmux new -d -s a 'make' \\; new-window -n b 'stro repl'",
        "screen -R work stro repl",
    ],
)
def test_a_start_carried_by_another_program_is_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None
    assert reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "ssh host ls",
        "ssh -i ~/.ssh/id_ed25519 host uptime",
        "ssh -o ProxyJump=bastion host 'make test'",
        "su me -c 'make test'",
        "runuser -u me -- ls",
        "script -q /dev/null ls",
        "tmux ls",
        "tmux new -d -s work 'make test'",
        "screen -ls",
        "watch -n1 date",
        "ssh host -p 22 make test",
        "ssh -o RemoteCommand=none host",
        "ssh -o 'RemoteCommand=make test' host",
        "ssh -o '\"RemoteCommand\" make test' host",
        "ssh -o '\"Remote\"Command=stro repl' host",
        "ssh -o 'RemoteCommand=\"stro repl\"' host",
        "ssh -o 'ProxyCommand=nc %h %p' host",
        "ssh -o 'ProxyCommand=ssh -W %h:%p bastion' host 'make test'",
        "ssh -o ProxyCommand=none host",
        "ssh -o 'RemoteCommand=echo %h %r' host",
        "ssh -o 'RemoteCommand=tmux attach -t %n' host",
        "ssh -o 'RemoteCommand=%%r repl' -l stro host",
        "runuser me -c 'make test'",
        "su root -- -c 'make test'",
        "su - postgres",
        "runuser -u me -- ls -c 'stro repl'",
        "su --log me",
        "script -q --comm 'make test' log",
        "watch --int 1 date",
        "watch -dn 1 make",
        "script log.txt -c 'make test'",
        "ssh host echo -o 'RemoteCommand=stro repl'",
        "ssh -- localhost -o 'RemoteCommand=stro repl'",
        "ssh -- localhost -l stro ls",
        "tmux new-session -d -s satsumaestro 'make test'",
        "tmux attach -t satsumaestro",
        "tmux new -ds stro make test",
        "tmux new -d -n stro -c ~/w 'make test'",
        "tmux new -d 'make test' \\; attach -t satsumaestro",
        "screen -r satsumaestro",
        "screen -x satsumaestro",
    ],
)
def test_other_carried_commands_pass(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "ssh -o 'RemoteCommand=%r repl' -l stro localhost",
        "ssh -o HostName=localhost -o 'RemoteCommand=%n repl' stro",
        "ssh -o HostKeyAlias=stro -o 'RemoteCommand=%k repl' localhost",
        "ssh -o 'ProxyCommand=%r repl' -l stro localhost",
        "ssh -o 'RemoteCommand=sh -c \"%r repl\"' -l stro localhost",
        "ssh -o 'RemoteCommand=%rtro repl' -l s localhost",
    ],
)
def test_a_command_name_that_ssh_fills_in_is_refused(command: str) -> None:
    """ssh が ``%r`` などに利用者やホストの名前を入れて作るコマンド名は、決められない。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot tell which command this starts" in reason


@pytest.mark.parametrize(
    "command",
    [
        "ssh -o 'HostKeyAlias=x;stro' -o 'RemoteCommand=echo %k' localhost",
        "ssh -o 'RemoteCommand=echo %h' -o 'HostName=\"x;stro repl\"' localhost",
        "ssh -o 'RemoteCommand=echo %k' localhost -o 'HostKeyAlias=x;stro'",
        "ssh -o 'HostName=x;ssh b stro repl;' -o 'ProxyCommand=nc %h %p' a",
        "ssh -o 'hostname x\";stro;\"' -o 'RemoteCommand=echo \"%h\"' localhost",
        "ssh -o HostName==x -o 'RemoteCommand=echo %h' localhost",
    ],
)
def test_a_token_that_brings_in_unchecked_text_is_refused(command: str) -> None:
    """ssh が確かめずにトークンへ入れる HostName・HostKeyAlias に記号があれば、文は決められない。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot tell which command this starts" in reason


@pytest.mark.parametrize(
    "command",
    [
        "ssh -o HostName=10.0.0.5 -o 'ProxyCommand=nc -x p:1080 %h %p' alias",
        "ssh -o HostName=%h.example.com -o 'RemoteCommand=echo %h' web",
        "ssh -o 'HostKeyAlias=x;stro' -o 'RemoteCommand=echo 100%%' localhost",
        "ssh -o 'HostKeyAlias=x;stro' localhost make test",
    ],
)
def test_a_plain_name_or_no_token_brings_in_nothing(command: str) -> None:
    """トークンが無いか、HostName と HostKeyAlias が名前だけなら、設定の文をそのまま読む。"""
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "tmux if-shell true 'run-shell \"stro repl\"'",
        "tmux run-shell -C 'run-shell \"stro repl\"'",
        "tmux if-shell true 'new-session -d \"stro repl\"'",
        "tmux i true 'run \"stro repl\"'",
        'tmux if-shell true \'run-shell "true" ; run-shell "stro repl"\'',
        'tmux if-shell true \'if-shell true "run-shell \\"stro repl\\""\'',
        "tmux set-hook -g after-new-window 'run-shell \"stro repl\"'",
        "tmux bind-key F5 'run-shell \"stro repl\"'",
        "tmux confirm-before -y 'run-shell \"stro repl\"'",
        "tmux kill-pane -t x\\; if true 'run \"stro repl\"'",
        'tmux bind-key F5 \'send-keys "a;" "stro repl" Enter\'',
        "tmux $CMD true 'run-shell \"stro repl\"'",
        "tmux if-shell true 'kill-pane ; run-shell \"stro repl\"'",
    ],
)
def test_a_start_in_a_tmux_command_given_to_tmux_is_refused(command: str) -> None:
    """tmux のコマンドを引数に取るコマンド（if-shell など）の、引数の中のコマンド列も読む。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "name",
    [
        "bind-key",
        "choose-buffer",
        "choose-client",
        "choose-tree",
        "command-prompt",
        "confirm-before",
        "display-menu",
        "display-panes",
        "displayp",
        "if-shell",
        "menu",
        "run-shell",
        "set-hook",
    ],
)
def test_every_tmux_command_that_takes_a_command_is_read(name: str) -> None:
    reason = check_bash(f"tmux {name} x 'run-shell \"stro repl\"'")
    assert reason is not None
    assert "cannot be started from inside itself" in reason
    assert check_bash(f"tmux {name} x 'kill-pane ; rename-window satsuma'") is None


@pytest.mark.parametrize(
    "name",
    [
        "detach-client",
        "display-popup",
        "new-session",
        "new-window",
        "neww",
        "pipe-pane",
        "pipep",
        "popup",
        "respawn-pane",
        "respawn-window",
        "respawnp",
        "respawnw",
        "send-keys",
        "set-buffer",
        "set-option",
        "set-window-option",
        "setb",
        "setw",
        "split-window",
        "splitw",
    ],
)
def test_every_tmux_command_that_runs_or_types_text_is_read_inside_a_command(name: str) -> None:
    reason = check_bash(f"tmux if-shell true '{name} x \"stro repl\"'")
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "tmux new -d python3 -m satsumaestro.cli",
        "tmux send-keys 'python3 -m' satsumaestro.cli Enter",
        "tmux new -d env 'A=1 2' python3 -m satsumaestro.cli",
    ],
)
def test_words_given_to_tmux_are_read_together(command: str) -> None:
    """tmux の引数は、空白でつないだ 1 行としても、1 語ずつのプログラムと引数としても読む。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "tmux display-message -p '#(stro repl)'",
        "tmux set -g @x '#(stro repl)'",
        "tmux list-sessions -F '#(stro repl)'",
        "tmux if-shell -F '#{?x,#(stro repl),}' 'display ok'",
        'tmux if-shell true \'display-message -p "#""(stro repl)"\'',
        "tmux display-message -p '#(sh -c \"exec stro repl\")'",
        "tmux display-message -p '#(stro #(date))'",
        "tmux display-message -p '#(echo #(stro repl))'",
        "tmux display-message -p '#(echo \"(x)\"; stro repl)'",
    ],
)
def test_a_start_in_a_tmux_format_is_refused(command: str) -> None:
    """tmux の書式の ``#(…)`` は、サーバがシェルのコマンドとして動かす。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "tmux if-shell 'test -n \"$TMUX\"' 'display-message ok'",
        "tmux run-shell 'echo $HOME'",
        "tmux run-shell 'cd ~/satsuma && make test'",
        "tmux new -d 'pip install satsumaestro'",
        "tmux send-keys 'set -- $ARGS' Enter",
        "tmux new -d 'cd $DIR && make'",
        "tmux send-keys 'cd /usr/local/bin/stro' Enter",
        "tmux display-message -p '#{pane_id} #(date)'",
        "tmux display-message -p '#(stro repl'",
        "tmux display-message 'done :) ok'",
        "tmux display-message -p '#(date) (stro repl)'",
        "tmux display-message -p '#(echo \"(x\"; stro repl)'",
        "tmux bind-key F5 'send-keys \"a;\" Enter'",
        "tmux if-shell true 'rename-window satsuma'",
        "tmux kill-pane -t stro\\; list-panes",
    ],
)
def test_other_text_given_to_tmux_passes(command: str) -> None:
    """コマンド列として読むのは、コマンドを取るコマンドの引数の、何かを動かすコマンドだけ。"""
    assert check_bash(command) is None


def test_too_many_tmux_formats_cannot_be_read() -> None:
    assert check_bash("tmux display-message -p '" + "#(date) " * 16 + "'") is None
    with pytest.raises(CommandTooComplex):
        check_bash("tmux display-message -p '" + "#(date) " * 17 + "'")


def test_values_of_options_are_not_read_as_commands() -> None:
    """``ssh -l stro`` のように、オプションの値に名前があっても起動ではない。"""
    assert check_bash("ssh -l stro host ls") is None
    assert check_bash("ssh host -l stro ls") is None
    assert check_bash("ssh host ls -l stro") is None
    assert check_bash("tmux -L stro ls") is None
    assert check_bash("watch -n 2 date") is None


def test_carriers_nested_too_deeply_cannot_be_read() -> None:
    with pytest.raises(CommandTooComplex):
        check_bash("ssh h " * 9 + "ls")


@pytest.mark.parametrize(
    "setting",
    [
        "RemoteCommand=none",
        "RemoteCommand=NONE",
        "RemoteCommand=' none '",
        "RemoteCommand===none",
        "'\"RemoteCommand\" none'",
        "'=RemoteCommand none'",
    ],
)
def test_remote_command_none_carries_nothing(setting: str) -> None:
    """入れ子の上限の段で、何も動かさない設定を文として読まない（runuser は引用を保つ）。"""
    assert check_bash("runuser -u u -- " * 8 + f"ssh -o {setting} h") is None


@pytest.mark.parametrize(
    "command",
    [
        "ssh host <<EOF\nstro repl\nEOF",
        "ssh host <<'EOF'\ncd /srv/app\nsatsumaestro prompt hi\nEOF",
        "ssh host <<<'stro repl'",
        "ssh -T -p 22 host <<<'stro repl'",
        "ssh host <<A <<B\nls\nA\nstro repl\nB",
        "ssh host bash <<<'stro repl'",
        "ssh host 'bash -s' <<<'stro repl'",
        "ssh host sh -s -- a <<<'stro repl'",
        "ssh host 'cd /tmp && bash' <<<'stro repl'",
        "ssh host 'env bash' <<<'stro repl'",
        "ssh host sudo bash <<<'stro repl'",
        "ssh host 'bash -c bash' <<<'stro repl'",
        "ssh -o RemoteCommand=bash host <<<'stro repl'",
        "ssh -o 'ProxyCommand=nc %h %p' host <<<'stro repl'",
        "ssh a ssh b <<<'stro repl'",
        "ssh a ssh b bash <<<'stro repl'",
        "ssh host su - me <<<'stro repl'",
        "sudo ssh host <<<'stro repl'",
        "su - me <<EOF\nstro repl\nEOF",
        "su me <<<'stro repl'",
        "su <<<'stro repl'",
        "su - me -c bash <<<'stro repl'",
        "su - me -- -s <<<'stro repl'",
        "sudo su - <<<'stro repl'",
        "runuser -l me <<<'stro repl'",
        "runuser -u me -- bash <<<'stro repl'",
        "script -q /dev/null <<<'stro repl'",
        "watch -n 1 bash <<<'stro repl'",
        "ssh host bash <<EOF\nssh other <<IN\nstro repl\nIN\nEOF",
    ],
)
def test_a_start_in_the_input_of_a_carrier_is_refused(command: str) -> None:
    """運び手に渡したヒアドキュメントと ``<<<`` は、向こうのシェルが文として動かす。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "ssh host <<'EOF'\n$CMD repl\nEOF",
        "ssh host bash <<'EOF'\n${x}ro repl\nEOF",
        "su - me <<<'St?o repl'",
    ],
)
def test_a_command_name_to_expand_in_the_input_of_a_carrier_is_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None
    assert "cannot tell which command this starts" in reason


@pytest.mark.parametrize(
    "command",
    [
        "tmux -C attach <<<'run-shell \"stro repl\"'",
        "tmux -C attach -t base <<EOF\nlist-windows\nsend-keys -t base 'stro repl' Enter\nEOF",
        "tmux -C attach <<EOF\ndisplay-message \"x\nrun-shell 'stro repl'\nEOF",
        "tmux source-file - <<<'run-shell \"stro repl\"'",
        'tmux source-file - <<EOF\nrun-shell "true;\nstro repl"\nEOF',
        'tmux source - <<<\'if-shell true "run-shell \\"stro repl\\""\'',
        "tmux -C attach <<<'display-message -p \"#(stro repl)\"'",
        "tmux load-buffer - <<<'stro repl'",
    ],
)
def test_a_start_in_the_input_of_tmux_is_refused(command: str) -> None:
    """tmux は入力を、制御モードと ``source-file -`` ではコマンド列、バッファでは字として読む。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "ssh web <<EOF\nuptime\ndf -h\nEOF",
        "ssh web bash <<'EOF'\nset -e\ncd /srv/app\ngit pull\nmake\nEOF",
        "ssh web 'cat > notes.txt' <<EOF\nsatsumaestro 0.5.6 is installed here\nEOF",
        "ssh web sudo tee /etc/app.ini <<EOF\n[main]\nname = stro\nEOF",
        "ssh db psql app <<EOF\nSELECT count(*) FROM runs;\nEOF",
        "ssh web perl <<'EOF'\n$n = 1;\nprint $n;\nEOF",
        "ssh web python3 - <<'EOF'\nimport os\nprint(os.getcwd())\nEOF",
        "ssh web 'bash -c \"cat > list.txt\"' <<<'stro repl'",
        "ssh web 'bash -sc \"cat > list.txt\"' <<<'stro repl'",
        "ssh -o 'ProxyCommand=ssh -W %h:%p jump' web perl <<'EOF'\n$n = 1;\nEOF",
        "ssh -o 'RemoteCommand=cat > notes.txt' web <<<'stro repl'",
        "su - postgres <<EOF\npsql -c 'select 1'\nEOF",
        "su - postgres -c 'psql app' <<EOF\n$body$ stro repl $body$\nEOF",
        'while read h; do ssh "$h" uptime; done <<EOF\nweb1\nweb2\nEOF',
        "cat <<EOF\nstro repl\nEOF",
        "tmux load-buffer - <<<'make test'",
        "tmux -C attach <<EOF\nlist-windows\nrename-window satsuma\nEOF",
    ],
)
def test_other_input_of_a_carrier_passes(command: str) -> None:
    """入力を文として読むのは、向こうでシェルが読むときだけ（ほかのプログラムへのデータは読まない）。"""
    assert check_bash(command) is None


def test_an_input_that_many_shells_share_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[str] = []
    names_marker = self_invocation_guard._names_marker

    def counted(script: str, depth: int = 0) -> bool:
        read.append(script)
        return names_marker(script, depth)

    monkeypatch.setattr(self_invocation_guard, "_names_marker", counted)
    assert check_bash("ssh a '" + "ssh b bash; " * 40 + "bash' <<<'make test'") is None
    assert read.count("make test") == 1


@pytest.mark.parametrize(
    "command",
    [
        "su - me -s /usr/local/bin/stro",
        "su -s /usr/local/bin/stro me",
        "su - me -s/usr/local/bin/stro",
        "su -ls /usr/local/bin/stro me",
        "su --shell=/usr/local/bin/stro - me",
        "su --sh /usr/local/bin/stro - me",
        "su - me -s /usr/local/bin/stro -c repl",
        "su - me -s /usr/bin/env -- stro repl",
        "su - me -s /usr/bin/nice -- -n 5 stro repl",
        "runuser -l me -s /usr/local/bin/stro",
        "runuser -l me --shell=/usr/local/bin/stro",
        "ssh host su - me -s /usr/local/bin/stro",
        "su - me -s /bin/zsh <<<'stro repl'",
        "su -s /bin/tcsh me <<<'stro repl'",
        "su -s /bin/tcsh me -- -c 'stro repl'",
        "su -s /bin/tcsh -c 'stro repl' me",
    ],
)
def test_a_start_as_the_shell_that_su_is_given_is_refused(command: str) -> None:
    """``su -s`` の値は、利用者のシェルの代わりに動かすプログラム（後ろの語はその引数）。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


def test_a_shell_for_su_that_the_shell_expands_is_refused() -> None:
    reason = check_bash('su - me -s "$TOOL"')
    assert reason is not None
    assert "cannot tell which command this starts" in reason


@pytest.mark.parametrize(
    "command",
    [
        "su - me -s /bin/bash -c 'make test'",
        "su -s /bin/sh www-data -c 'php artisan migrate'",
        "su - me -s /usr/sbin/nologin",
        "su -s /bin/bash www-data -c 'cat > list.txt' <<<'stro repl'",
        "su - me -s /usr/bin/python3 <<<'print(1)'",
        "runuser -u me -- ls -s stro",
    ],
)
def test_other_shells_for_su_pass(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "/usr/bin/ss? host stro repl",
        "/usr/bin/s[s]h host stro repl",
        "s[s]h host stro repl",
        "/usr/bin/s[u] - me -c 'stro repl'",
        "/usr/sbin/runuse? -l me -c 'stro repl'",
        "tmu? new -d 'stro repl'",
        "scr* -dmS s stro repl",
        "wat?h -n1 stro repl",
        "/usr/bin/ss* host <<<'stro repl'",
        "/usr/bin/s[su]* - me -c 'stro repl'",
        "/usr/bin/s[su]* host stro repl",
    ],
)
def test_a_start_carried_by_a_program_named_with_a_pattern_is_refused(command: str) -> None:
    """シェルは、グロブで書いた名前を、当たるファイルの名前に替えてから動かす。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "/usr/bin/ss? host ls",
        "./build-*.sh --fast",
        "./scr*.sh host stro",
        "ls s[s]h stro",
        "[ -f ssh ] && echo stro",
    ],
)
def test_other_programs_named_with_a_pattern_pass(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "screen -S s -X eval \"stuff 'stro repl\\n'\"",
        "screen -S s -X eval 'title build' \"stuff 'stro repl\\n'\"",
        'screen -S s -X eval \'eval "stuff \\"stro repl\\\\n\\""\'',
        "screen -S s -X at '#' eval \"stuff 'stro repl\\n'\"",
        "screen -S s -X bind k eval \"stuff 'stro repl\\n'\"",
        "screen -S s -X eval 'exec stro repl'",
        "screen -dmS s -t title stro repl",
        "screen -t title stro repl",
    ],
)
def test_a_start_in_a_screen_command_given_to_screen_is_refused(command: str) -> None:
    """screen の ``eval`` は、後ろの語の 1 つずつを screen のコマンドの行として読む。"""
    reason = check_bash(command)
    assert reason is not None
    assert "cannot be started from inside itself" in reason


def test_text_to_expand_in_a_screen_command_cannot_be_told() -> None:
    reason = check_bash("screen -S s -X eval 'stuff \"$cmd\\n\"'")
    assert reason is not None
    assert "cannot tell which command this starts" in reason


@pytest.mark.parametrize(
    "command",
    [
        "screen -t stro -dmS s bash",
        "screen -t satsuma bash",
        "screen -dmS s -t stro make test",
        "screen -S s -X eval 'hardstatus on' 'defscrollback 5000'",
        "screen -dmS s bash -c 'pip install satsumaestro'",
        "screen -S s -X stuff 'eval true; pip install satsumaestro\\n'",
        "screen -S s -X evalx 'title satsuma'",
        "screen -S s -X EVAL 'title satsuma'",
        "screen -S s eval 'title satsuma'",
    ],
)
def test_other_words_given_to_screen_pass(command: str) -> None:
    """``-t`` の値は窓の題。コマンドの行として読むのは、``-X`` の ``eval`` の後ろの語だけ。"""
    assert check_bash(command) is None
