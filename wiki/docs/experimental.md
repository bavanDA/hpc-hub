# Experimental features

Use this page to turn on features that are still in progress, and to see what each one does. They are off by default.

!!! warning

    These features may change or break. Turn them on in **Settings**, under **Experimental**.

## Papers (LaTeX)

Papers is an editor for a LaTeX paper in a project on the cluster. The cluster builds the paper with latexmk, and git keeps a history of your changes.

1. Turn on **Papers**.
2. Open a project made as a **LaTeX paper**.

Text you didn't save is kept on your computer or phone, and is back when you open the paper again, also after you
closed HPC Hub. It goes when you save or discard it. When you haven't opened the paper for 30 days, HPC Hub says so,
and the text goes a week or more after that. Opening the paper keeps the text of all its files, and their 30 days
start again.

How the build runs:

- latexmk reads your own latexmkrc only: `~/.config/latexmk/latexmkrc`, else `~/.latexmkrc`. A `latexmkrc` or
  `.latexmkrc` in the paper's folder or repository is not used, and the build output says so. Put the settings you
  trust in your own file.
- TeX runs without shell escape and writes files only inside the paper's folder. With the lualatex engine on an older
  TeX Live, Lua code could still write elsewhere; the build output warns you when that is so.
- **Commit** commits every change but build files. New files that appeared during a build (for example one made by
  `filecontents`) stay out too, except the paper's own PDF, and the message names them. To put one in the
  repository, name it in a split commit, or run `git add` on it in a terminal. This helps you see what a document
  made; it does not make a document you don't trust safe to build, as it can also print a file of yours in the PDF.

## Skills

A skill is a set of instructions for an agent. You add skills so the agents on each cluster follow them.

1. Open the **Skills** tab of **Agents**.
2. Add a skill from HPC Hub's own set, or from a git repository.

## Scheduled agents

A scheduled agent runs a task at set times, for example every night at 02:00. Each run is a Slurm job, so the task runs while your laptop is off and uses your allocation like any other job.
