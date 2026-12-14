from __future__ import annotations

import pytest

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
