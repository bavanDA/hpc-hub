"""GitHub's own gh on a cluster that doesn't have it: its official release goes into ~/.local/bin (no root)."""

GH_VERSION = "2.105.0"  # when GitHub's API doesn't answer with the latest release
RELEASES = "https://github.com/cli/cli/releases"  # gh's official builds, with their checksums


def install_gh() -> str:
    """Shell that puts gh's official release for this machine into ~/.local/bin, checked against its checksum.
    Succeeds when it is there; says the version in $v. Else $why says what went wrong: link, build, net (no way to
    GitHub from there), download, sum or save."""
    latest = ("v=$(curl -fsSL --connect-timeout 15 -m 30 "
              "https://api.github.com/repos/cli/cli/releases/latest 2>/dev/null | "
              "sed -n 's/.*\"tag_name\": *\"v\\([0-9][0-9.]*\\)\".*/\\1/p' | head -n 1)")
    return " ".join([
        f"{latest}; v=${{v:-{GH_VERSION}}};",
        'case "$(uname -m)" in x86_64|amd64) a=amd64;; aarch64|arm64) a=arm64;; *) a=;; esac;',
        f'f="gh_${{v}}_linux_$a"; u="{RELEASES}/download/v$v";',
        'g="$HOME/.local/bin/gh"; if [ -L "$g" ] || { [ -e "$g" ] && ! head -c 4 "$g" | grep -q ELF; }; then',
        'echo "~/.local/bin/gh is a link or a script of your own, so it stays as it is."; why=link; false;',
        'elif [ -z "$a" ]; then echo "gh has no build for $(uname -m) here."; why=build; false; else',
        'echo "  $u/$f.tar.gz"; why=save; t=$(mktemp -d) &&',
        '{ why=download; curl -fsSL --connect-timeout 15 -o "$t/$f.tar.gz" "$u/$f.tar.gz" &&',
        'curl -fsSL --connect-timeout 15 -o "$t/sums" "$u/gh_${v}_checksums.txt" ||',
        # curl's own numbers: no such host (5, 6), no connection (7), no answer in time (28), cut off (18, 35, 52, 56);
        # 23: the file can't be written
        '{ case $? in 5|6|7|18|28|35|52|56) why=net;; 23) why=save;; esac; false; }; } &&',
        '{ why=sum; ( cd "$t" && grep " $f.tar.gz$" sums | sha256sum -c --quiet - ); } &&',
        '{ why=save; tar -xzf "$t/$f.tar.gz" -C "$t"; } &&',
        'mkdir -p "$HOME/.local/bin" && cp "$t/$f/bin/gh" "$HOME/.local/bin/gh" && chmod 755 "$HOME/.local/bin/gh";',
        'ok=$?; rm -rf "$t"; [ "$ok" = 0 ]; fi',
    ])
