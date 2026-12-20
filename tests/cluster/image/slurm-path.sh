# shellcheck shell=bash
# Slurm's commands are on a login shell's PATH only, as on clusters where a module or profile script adds them: a
# plain "ssh login squeue" doesn't find them (HPC Hub's find_slurm then uses a login shell's PATH)
if shopt -q login_shell 2>/dev/null; then
    case ":$PATH:" in *:/opt/slurm/bin:*) ;; *) PATH="/opt/slurm/bin:$PATH" ;; esac
fi
