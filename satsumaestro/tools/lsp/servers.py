"""言語→サーバ既定表・拡張子→言語解決。"""

from __future__ import annotations

from pathlib import Path

from satsumaestro.osdep.process import launch_argv

EXTENSION_LANGUAGES: dict[str, str] = {
    **dict.fromkeys((".py", ".pyi"), "python"),
    **dict.fromkeys((".ts", ".tsx", ".mts", ".cts"), "typescript"),
    **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs"), "javascript"),
    ".go": "go",
}

DEFAULT_SERVERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "python": (("pyright-langserver", "--stdio"), ("pylsp",)),
    "typescript": (("typescript-language-server", "--stdio"),),
    "javascript": (("typescript-language-server", "--stdio"),),
    "go": (("gopls",),),
}


def language_for_path(path: Path) -> str | None:
    """拡張子から言語を解決する。"""
    return EXTENSION_LANGUAGES.get(path.suffix.lower())


def resolve_server_command(
    language: str, overrides: dict[str, list[str]], *, path: str | None = None
) -> list[str] | None:
    """言語のサーバ起動コマンドを解決する（``path`` は探す PATH・既定は ``os.environ``）。"""
    # Windows は先頭を PATH で探した絶対パスに替える
    override = overrides.get(language)
    if override:
        return launch_argv(override, path=path)
    for candidate in DEFAULT_SERVERS.get(language, ()):
        if (argv := launch_argv(candidate, path=path)) is not None:
            return argv
    return None
