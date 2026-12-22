---
name: hpchub
description: Reach the user's other clusters, copy files or folders between clusters, and run Slurm jobs on them, one or several at once, with the hpchub command (HPC Hub). Use when the user asks whether you can reach or use another of their clusters, asks you to copy a file or folder to or from another cluster, wants jobs to run on another cluster or on more than one, or asks how such a run is going. Never ssh or scp to another cluster.
---

# Run jobs on several clusters with hpchub

`hpchub` (in ~/.local/bin; call `~/.local/bin/hpchub` if it is not on PATH) talks to HPC Hub on the user's laptop,
which is signed in to their clusters. Run it in the project's folder. Every op prints JSON; exit code 1 means it
failed, and stderr says why. `hpchub help` lists the ops. Arguments are one JSON object:
`hpchub plan '{"jobs": [...]}'` or `hpchub plan - < f.json`.

How a run works:

- The project goes on a private GitHub repository (made with `gh` if the folder has none) and each cluster gets
  a clone of it, by default in the same place under its home folder. Data too big for git can be copied by HPC
  Hub (`"data"` in setup).
- The run's own files (run.json, the order of the jobs on each cluster, claims, events and the shared notes) live
  on a separate branch, `hpc-hub-runs`, in a small clone at `~/.hpc-hub/runs/<run>/sync` on each cluster. The
  user's branch never gets them.
- Every cluster gets the same jobs in a different order, so the clusters start different jobs first. A job too big
  for a cluster's queue never goes there. The first copy to start claims the job with a git push, and GitHub takes only
  one: the other copies stop without running it, also while the laptop is off.
- Each job runs its script with bash in the project folder: `bash <script> <args>`. The script's own #SBATCH lines
  are ignored. The job's memory, cores and time come from run.json; the queue comes from the cluster's compute
  settings in HPC Hub, and so do the account and QoS, unless the cluster was given its own `partition`, `account` and
  `qos` (the user's picks). Every job and resubmit on that cluster uses them.
- Job output and the agent's logs are in `~/.hpc-hub/runs/<run>/logs` on each cluster. Results stay on the clusters;
  they never go into the repository. When a job fails, the last 80 lines of its output go in the run's `reports`
  folder on the `hpc-hub-runs` branch, so the agent can read them from another cluster. Only when the repository is
  private (`"private"` in setup's answer): say so to the user when it is not.
- ONE cluster has the run's agent (Claude or Codex, the user's pick). It looks every 5 minutes, from scrontab or from
  a small 1-core job. Nothing keeps running on the other clusters. When a job fails anywhere it reads the report and
  fixes it (at most 2 times per job). A fix of the job's size (memory, time, cores) opens the job again at once. A
  fix of the code goes on a branch of its own (`hpc-hub-fix/<run>-<job>-<try>`) as a pull request to the user's
  branch, and the job waits: tell the user to review and merge it. Once merged, the job opens again; closed, it gives
  up. The repository's own checks (GitHub Actions) may run on that branch as soon as it is pushed, before the review:
  say so when the repository has some. The proposal never changes their files (`.github` and the like) or files for
  agents, and submodules can't be changed. The agent reads and writes only its copy of the project and its own folder. Codex does that in its own
  sandbox: on a cluster where that does not work it does not start, the job gives up, and its log says why (pick
  Claude there). An opened job goes into the queue on the agent's cluster at once, and on the others when HPC Hub visits them
  (every 5 minutes while it is open) or when a job of the run starts or ends there.
- When a cluster's queue is full, or there are more jobs than fit in the time submit has, submit sends what it can and
  lists the rest under `"later"`: they go by themselves, when there is room and over the next minutes. When a submit
  broke off, run it again for the same run: it goes on from there, and no job is sent twice.
- The compute nodes must reach GitHub to claim jobs. A copy that can't reach it for 10 minutes does not run, and goes
  again later, at most 3 times there.

## Steps (always in this order)

1. Ask the user which experiments or jobs to run. Read their job scripts, then list each job with its name,
   script, arguments, memory, cores and time limit (`{"name": "g07", "script": "run.sh", "args": "--gene 7",
   "mem": "64G", "cores": 8, "time": "12:00:00"}`), and let the user correct it.
2. Run `hpchub clusters`. Show the clusters with their biggest node and job limits.
3. The clusters to use come from the user, never from you:
   - When `hpchub clusters` has a non-empty `"picked"` list, use it: those clusters, in that order (`rank`, 1 =
     the one that starts at the top of the job list), each with its `folder`, `partition` (the queue), `account` and
     `qos`. The one with an `agent` runs the run's agent. Say which ones
     you will use. Never ask the user to type ranks when `"picked"` has them.
   - Otherwise ASK the user to press the **{clusters_button}** button at the top of this chat, tick the clusters,
     put them in order and press **Use these**. Wait for their message.
   - A message that starts with "Use these clusters, in this order:" comes from that button. Each cluster in it
     reads `<rank>. <name> [<id>] (account <account>; queue <partition>; priority <qos>; folder <folder>).`, one of
     them with `; agent <Claude|Codex>` before the `)`, a cluster may end with `; SU cap <SU>` and
     `; no jobs here`, and `default` means the cluster's own setting (leave that field out). Run `hpchub clusters`
     again: `"picked"` has the same picks.
   - Only if the button can't be used, ASK the user to rank the clusters and say which one runs the
     agent (claude or codex). Never pick the order yourself.
   The cluster you run on holds the project: it must be one of them. A cluster may name its own `"folder"`.
4. Run `hpchub plan` with the jobs and the ranked clusters, each as
   `{"id": "...", "rank": 1, "folder": "...", "partition": "...", "account": "...", "qos": "..."}` (leave out the
   empty ones), and `"agent": "claude"` or `"codex"` on one of them only. Show the plan: which clusters can run each job, the
   order on each cluster, and every check. Fix what the user wants, and plan again.
5. Ask the user before `hpchub setup` with the same jobs and clusters, plus `"data"` (`"none"`, `"globus"` or
   `"laptop"`) and `"copy_chats"` from their answers. HPC Hub also asks them in the app: wait for it. Clusters
   whose nodes fit no job are left out (`"left_out"`). Check `"setup"`: `ok`, and each cluster's `text` when it is
   not ok. Tell the user about `big_files` (not in git) and `uncommitted` changes (not sent). `"copies"` lists the
   data copies HPC Hub started and any it skipped, with why.
6. Ask the user before `hpchub submit '{"run": "<id>"}'`. HPC Hub asks them again, and refuses while the data
   copies still run. Report each cluster's `jobs`, `later`, `watcher` and `error`.
7. Report progress with `hpchub status '{"run": "<id>"}'`: each job's cell on each cluster (waiting, running,
   done, failed, fixed, cancelled, lost when it ran elsewhere, noclaim when its node could not reach GitHub, capped
   when that cluster reached its SU cap, nojobs where Jobs here is off), `claimed_by`, `su` (each cluster's SU used and cap), when the agent last
   looked, and `clusters` that did not answer. Explain failures and the fixes in `hpchub notes`.

`hpchub stop '{"run": "<id>"}'` cancels the waiting jobs and the agent (HPC Hub asks first). `hpchub status`
with no run lists the runs in this project.

## Copy files or folders between clusters

When the user asks you to copy a file or folder to or from another cluster:

1. Run `hpchub clusters` to see the connected cluster ids.
2. Run `hpchub ls '{"cluster": "<target>", "path": ""}'` to see the user's storage folders (home, scratch,
   project) on that cluster, or give a `"path"` to list one folder. On another cluster, only the
   folder the user picked for this project in the Clusters window is listed at once; any other needs their yes in
   HPC Hub.
3. Run `hpchub copy '{"path": "<file-or-folder>", "to": "<target>", "into": "<dest-folder>", "how": "auto", "wait": true}'`.
   - `"from"` is the cluster you run on unless you name another; set `"from": "<other>"` and `"to": "<here>"` to
     pull files here.
   - `"path"` may be relative to your current folder, or a full path.
   - `"how": "auto"` uses Globus when both clusters are set up for it, else copies through the user's computer.
     Over 50 GB through the computer is refused: then use `"how": "globus"` or ask the user.
   - `"skip": ["logs"]` leaves out subfolders by name. With `"wait": false` it answers at once; check on the copy
     with `hpchub transfers '{"id": "<transfer-id>"}'`. `hpchub transfers` lists only the copies hpchub started.
   - HPC Hub asks the user first, showing the size, the way it goes, and that files with the same names in the
     destination are replaced.
   - Hidden files and folders (names starting with a dot), the whole home folder and system folders can't be
     copied or listed.

## Rules

- Each `setup`, `submit`, `stop` and `copy` spends compute time or copies data: never run one the user has not agreed to.
- When HPC Hub answers that the user said no, stop and ask what to change.
- No answer for a while means HPC Hub may be closed or asking the user something: tell the user, do not retry in
  a loop.
- Never change the `hpc-hub-runs` branch or the files in `~/.hpc-hub/runs` yourself.
- The SU cap on a cluster is the user's. Once the run's jobs there used it up, no new job starts there; running ones
  finish. Tell the user; only they change it (Change cap on the Jobs page). Never work around it.
- A cluster with Jobs here off (`"jobs": false` in `"picked"`) stays in the run but gets no jobs. Only the user
  changes it, in the Turbo window. Never work around it.
