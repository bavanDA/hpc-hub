"""Does a committed version of a paper name a file that git ignores, so that its PDF is made without it? Read from the
version's own TeX files, from the paper on through what it takes in, each name with the folder and ending that TeX looks
for. A name that TeX puts together as it runs isn't found: no word about a file is better than a wrong one."""

import posixpath
import shlex

# stdin: the files git ignores, NUL after each. argv: the version, the paper from the repository's top, "text" for only
# what \input and its like take in. Prints one such file, or nothing.
SCRIPT = r"""
use strict;
no warnings;
my ($commit, $main, $text_only) = @ARGV;
my %ignored = map { chomp; $_ => 1 } grep { -f } map { chomp; $_ } <STDIN>;
exit if !%ignored;
sub git { open my $h, "-|", "git", @_ or exit; local $/ = $_[0] eq "ls-tree" ? "\0" : undef; my @got = <$h>; @got }
my %kept = map { chomp; $_ => 1 } git(qw(ls-tree -r -z --name-only --full-tree), $commit);

my $braces = qr/(\{(?:[^{}\\]++|\\.|(?-1))*+\})/s;
my $opt = qr/(?:\s*\[(?:[^\[\]]++|\[[^\[\]]*+\])*+\])?/s;
my $arg = qr/\s*\{\s*(?:\{([^{}]*)\}([^{}]*)|([^{}]*))\s*\}/s;
my $name = qr/\s*\{\s*([^{}]*?)\s*\}/;
my $word = qr/(?![A-Za-z@])/;
my @figures = map { $_, uc } qw(.pdf .png .jpg .jpeg .eps .mps);
my $figure = qr/\.(?:pdf|png|jpe?g|eps|mps|svg|bb|tikz|pgf)\z/i;
my ($top) = $main =~ m!^(.*/)!s;
(my $job = $main) =~ s!^.*/|\.[^./]*\z!!sg;
my (%macro, %text, %seen, @paths, %only);

sub path {  # from the paper's folder to the repository's top; "" when it leads out of it
    my $p = shift;
    return "" if $p =~ m!^[/~]!;
    my @p;
    for (split m!/+!, "$top$p") {
        next if $_ eq "." || $_ eq "";
        if ($_ ne "..") { push @p, $_ } elsif (@p) { pop @p } else { return "" }
    }
    join "/", @p;
}
sub plain {  # the name TeX gets, "" when it isn't known here
    my $n = join "", grep { defined } @_;
    for (1 .. 5) {
        $n =~ s/\\([A-Za-z@]+)(?:\s*\{\}|\s*)/
            $1 eq "jobname" ? $job : $macro{$1} && !$macro{$1}[0] ? $macro{$1}[2] : "\\$1 "/gex or last;
    }
    $n =~ s/\s+/ /g;
    $n =~ s/^[ "]+|[ "]+\z//g;
    $n =~ /[\\#{}]/ || length $n > 1000 ? "" : $n;
}
sub clean {
    my $t = shift;
    $t =~ s/(?<!\\)((?:\\\\)*)%.*/$1/g;
    $t =~ s/\\begin\{(comment|(?:B|L)?[Vv]erbatim|lstlisting|minted|filecontents)(\*?)\}.*?\\end\{\1\2\}//sg;
    $t =~ s/\\(?:verb|lstinline)\b\*?([^\w\s{\[*]).*?\1//g;
    $t =~ s/\\iffalse$word.*?\\fi$word//sg;
    $t =~ s/\\(?:end\{document\}|endinput$word).*//s;
    $t =~ s/\\detokenize\s*\{([^{}]*)\}/$1/g;
    $t;
}
sub learn {  # takes the macros out of a text: what one names counts where it is used
    my $t = shift;
    $t =~ s/\\(?:(?:re)?newcommand|providecommand|DeclareRobustCommand)\*?\s*\{?\s*\\([A-Za-z@]+)\s*\}?\s*
        (?:\[(\d)\])?\s*(\[[^\[\]]*\])?\s*$braces/define($1, $2 || 0, $3, $4)/gsex;
    $t =~ s/\\[gex]?def\s*\\([A-Za-z@]+)((?:\#\d)*)\s*$braces/define($1, length($2) \/ 2, undef, $3)/gsex;
    $t;
}
sub define {
    my ($name, $n, $first, $body) = @_;
    $macro{$name} = [$n, $first, substr $body, 1, -1];
    " ";
}
my $takes = qr/\\(?:input|include\w*|bibliography\w*|add\w*|usepackage|RequirePackage|LoadClass|sub\w+|import
    |inputfrom|InputIfFileExists|IfFileExists|lstinputlisting|verbatiminput|VerbatimInput|DTL\w+|csv\w+
    |pgf\w+|graphicspath)$word/x;
sub used {  # the text with what its macros stand for after it
    my $t = shift;
    my %files = map { $_ => 1 } grep { $macro{$_}[2] =~ $takes } keys %macro;
    for (1 .. 3) {
        my $before = keys %files;
        for my $m (keys %macro) { $files{$1} && ($files{$m} = 1) while $macro{$m}[2] =~ /\\([A-Za-z@]+)/g }
        last if $before == keys %files;
    }
    my ($all, $part) = ($t, $t);
    for (1 .. 4) {
        my $more = "";
        while ($part =~ /\\([A-Za-z@]+)/g) {
            my $m = $files{$1} ? $macro{$1} : next;
            my ($n, $first, $body) = @$m;
            my @args;
            if (defined $first) {
                push @args, $part =~ /\G\s*\[([^\[\]]*)\]/gc ? $1 : substr $first, 1, -1;
            }
            while (@args < $n && $part =~ /\G\s*$braces/gc) { push @args, substr $1, 1, -1 }
            next if @args < $n;
            $body =~ s/#(\d)/$args[$1 - 1]/g;
            $more .= "$body\n";
            last if length $more > 5_000_000;
        }
        last if $more eq "";
        $all .= "\n$more";
        $part = $more;
    }
    $all;
}

# each: [the places TeX looks in turn, 1 when it is text of the paper, the folder that names in it go from]
sub named {
    my ($t, $dirs) = @_;
    my @out;
    my $find = sub {  # a name, the endings TeX adds, whether it is text, more folders
        my ($n, $ends, $is_text, @more) = @_;
        return if $n eq "";
        push @out, [[map { my $d = $_; map { path("$d$n$_") } @$ends } @more, @$dirs], $is_text];
    };
    while ($t =~ /\\graphicspath\s*\{((?:\s*\{[^{}]*\})+)\s*\}/g) {
        my $all = $1;
        while ($all =~ /\{([^{}]*)\}/g) {
            my $p = plain($1);
            push @paths, $p if $p ne "" && !grep { $_ eq $p } @paths;
        }
    }
    while ($t =~ /\\(?:input|InputIfFileExists|IfFileExists|loadglsentries)$word$opt$arg/g) {
        $find->(plain($1, $2, $3), [".tex", ""], 1);
    }
    while ($t =~ /\\input\s+(?:"([^"]+)"|([^\s{}"%]+))/g) { $find->(plain($1, $2), [".tex", ""], 1) }
    while ($t =~ /\\include$word$arg/g) {
        my $n = plain($1, $2, $3);
        $find->($n, [".tex"], 1) if !%only || $only{$n};
    }
    while ($t =~ /\\subfile(?:include)?$word$arg/g) {
        my $n = plain($1, $2, $3);
        $find->($n, [".tex", ""], 1);
        $out[-1][2] = $1 if $n =~ m!^(.*/)!;
    }
    while ($t =~ /\\(sub)?(?:import|inputfrom|includefrom)\*?$arg$arg/g) {
        my ($sub, $d, $n) = ($1, plain($2, $3, $4), plain($5, $6, $7));
        next if $d eq "" || $n eq "";
        $d = $dirs->[0] . $d if $sub;
        $d .= "/" if $d !~ m!/\z!;
        push @out, [[path("$d$n.tex"), path("$d$n")], 1, $d];
    }
    while ($t =~ /\\(?:usepackage|RequirePackage(?:WithOptions)?)$word$opt$arg/g) {
        $find->(plain($_), [".sty"]) for split /,/, $3;
    }
    while ($t =~ /\\(?:documentclass|LoadClass(?:WithOptions)?)$word$opt$arg/g) { $find->(plain($3), [".cls"]) }
    while ($t =~ /\\(bibliography|bibliographystyle)$word$arg/g) {
        my $end = $1 eq "bibliography" ? ".bib" : ".bst";
        for (split /,/, $4) { my $n = plain($_); $n =~ s/\Q$end\E\z//; $find->($n, [$end]) }
    }
    while ($t =~ /\\(?:addbibresource|addglobalbib|addsectionbib)$word$opt$arg/g) { $find->(plain($1, $2, $3), [""]) }
    while ($t =~ /\\(?:includegraphics|includepdf|adjincludegraphics|adjustimage|pgfimage)$word\*?$opt$opt$arg/g) {
        my $n = plain($1, $2, $3);
        $find->($n, $n =~ $figure ? [""] : ["", @figures], 0, @paths);
    }
    while ($t =~ /\\includestandalone$word$opt$arg/g) { $find->(plain($1, $2, $3), [".tex", ".pdf"], 1) }
    while ($t =~ /\\(?:lstinputlisting|verbatiminput|[BL]?VerbatimInput|csvautotabular|csvautolongtable|csvreader
        |csvloop|pgfplotstabletypeset|pgfplotstableread|DTLloaddb$opt\s*\{[^{}]*\}
        |inputminted$opt\s*\{[^{}]*\})\*?$opt$arg/gx) {
        $find->(plain($1, $2, $3), [""]);
    }
    while ($t =~ /\\addplot3?$word([^;]*);/g) {
        my $plot = $1;
        $find->(plain($1, $2, $3), [""]) while $plot =~ /\b(?:table|file|graphics)\b$opt$arg/g;
    }
    @out;
}

# through the version's files, until neither a file nor a macro nor a folder of figures is new
my @files = ([$main, [""]]);
my ($was, $read, @names) = ("");
for (1 .. 10) {
    @names = ();
    for (my $i = 0; $i < @files && $i < 500; ++$i) {
        my ($f, $dirs) = @{$files[$i]};
        if (!exists $text{$f}) {
            my ($t) = $read < 20_000_000 ? git("cat-file", "blob", "$commit:$f") : "";
            $read += length $t;
            # what the paper writes itself as it is built is there
            $kept{path($1)} = $kept{path("$1.tex")} = 1 while $t =~ /\\begin\{filecontents\*?\}$opt$name/g;
            $t = clean($t) if length $t < 5_000_000;
            if ($t =~ /\\includeonly\s*\{([^{}]*)\}/) { $only{plain($_)} = 1 for split /,/, $1 }
            $text{$f} = learn(length $t < 5_000_000 ? $t : "");
        }
        for my $n (named(used($text{$f}), $dirs)) {
            push @names, $n;
            my ($there) = grep { $_ ne "" && $kept{$_} } @{$n->[0]} or next;
            next if $there !~ /\.(?:tex|tikz|pgf|sty|cls)\z/i;
            my $in = defined $n->[2] ? [$n->[2], @$dirs] : $dirs;
            push @files, [$there, $in] if !$seen{join "\0", $there, @$in}++ && @$in < 10;
        }
    }
    my $now = join " ", scalar @files, scalar keys %macro, scalar @paths, scalar keys %only;
    last if $now eq $was;
    $was = $now;
}
for (@names) {
    my ($places, $is_text) = @$_;
    next if $text_only && !$is_text || grep { $kept{$_} } @$places;
    if (my ($lacks) = grep { $ignored{$_} && $_ ne "$top$job.pdf" } @$places) { print "$lacks\n"; exit }
}
"""


def lacks(root: str, commit: str, main: str, ignored: str, env: str, text: bool = False) -> str:
    """Shell that prints a file the paper of this commit names, which git ignores and the commit doesn't have. ignored:
    shell that gives such files now, NUL after each. text: only a file whose text is part of the paper's."""
    return (f"(cd {shlex.quote(root)} && {ignored} | {env} perl -0 -e {shlex.quote(SCRIPT)} -- "
            f"{shlex.join([commit, posixpath.normpath(main), 'text' if text else ''])})")
