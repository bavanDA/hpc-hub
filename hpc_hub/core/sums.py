"""The sum of a file on a server, to tell whether it changed or arrived whole, with what is there to make it."""

# Shell, one line: hpchub_sum [256 or 1] prints the sha256 (or sha1) of stdin in hex. It prints nothing and fails where
# there is no tool that works (each has to know the sum of nothing first), and prints nothing for what can't be read.
# A python3 that hangs is given up.
# A caller must take nothing as "can't tell", never as a sum. (1) and not 1): a Mac's bash 3.2 ends a $(...) there
SUM = ("hpchub_by() { case $1 in (1) \"sha${2}sum\" ;; (2) shasum -a \"$2\" ;; (3) python3 -I -c 'import hashlib, sys; "
       "print(hashlib.new(\"sha\" + sys.argv[1], sys.stdin.buffer.read()).hexdigest())' \"$2\" ;; "
       "(4) openssl dgst \"-sha$2\" -r ;; esac; }; "
       "hpchub_sum() { if [ \"${1:-256}\" = 1 ]; then set -- 1 da39a3ee5e6b4b0d3255bfef95601890afd80709; "
       "else set -- 256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855; fi; "
       "for hpchub_n in 1 2 3 4; do "
       "[ $hpchub_n != 3 ] || ! command -v timeout >/dev/null 2>&1 || "
       "timeout -k 1 10 python3 -I -c '' </dev/null >/dev/null 2>&1 || continue; "
       "[ \"$(hpchub_by $hpchub_n $1 </dev/null 2>/dev/null | cut -d' ' -f1)\" = $2 ] || continue; "
       "hpchub_by $hpchub_n $1 2>/dev/null | cut -d' ' -f1; return; done; return 1; }; ")
TOOLS = "sha256sum, shasum, python3 or openssl"
